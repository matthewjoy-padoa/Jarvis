"""L'écran d'un client (cockpit) : « À toi de jouer », les injections, et le lancement d'un jalon entier."""

import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from jarvis import cockpit, launch_checks, main, next_steps
from jarvis.dag_page import DagEntry
from jarvis.models import Action, Deployment, ResourceInjection, RetourRecette
from jarvis.sources import ALREADY_RUNNING, MISSING, ActionResult
from jarvis.sources.airflow import AirflowSource, Loading
from jarvis.sources.dag_chain import ChainRunner, DagChain, SKIPPED, Step
from jarvis.sources.dag_watch import RUN_STOPPED, DagWatch
from jarvis.sources.dags import DagChoice

J1, J2 = "Jalon 1 : Salariés", "Jalon 2 : Visites"
PAGE = "/deploiements/acme"
EVERY = f"{PAGE}?jalon=toutes"  # tous les jalons, choisi dans le menu ; sans choix, le jalon en cours
YESTERDAY = datetime.now() - timedelta(days=1)


def injection(n: int, resource: str, milestone: str, status: str = "À faire") -> Action:
    return Action(title=f"Injecter {resource}", injection=True, status=status, resources=[resource], milestone=milestone,
                  notion_url=f"https://www.notion.so/x-{n:032x}")


def ticket(n: int, title: str, **more) -> Action:
    return Action(title=title, status="À faire", teams=["INTE"], notion_url=f"https://www.notion.so/x-{n:032x}", **more)


def run(i: int, resource: str, status: str, env: str = "snap", **more) -> DagWatch:
    return DagWatch(id=i, slug="acme", client="Acme", customer="acme", dag_id=f"etl-{resource}", run_id=f"r{i}", padoa_env=env, card="",
                    started_at=YESTERDAY, status=status, **more)


ACTIONS = [injection(1, "firm", J1, "Terminé"), injection(2, "employee", J1), injection(3, "contract", J1), injection(4, "visit_histo", J2),
           injection(5, "med_tag", J2), injection(6, "vaccine", J2),
           ticket(7, "Relancer le client", due=date.today() - timedelta(days=2)), ticket(8, "Préparer la recette", due=date.today() + timedelta(days=5))]


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Un client en construction : employee vert, contract jamais lancé, visit_histo en échec, med_tag sans DAG."""
    d = Deployment(slug="acme", client="Acme", software="Uegar", orchestrator=["acme"], configured=True, notion_url="https://notion.test/x",
                   synced_at="01/11/2026 09:00", actions=ACTIONS, injection_counts={"Terminé": 1, "À faire": 5})
    dags = [DagChoice(f"etl-{r}", "acme", "etl", "", (r,)) for r in ("contract", "employee", "firm", "vaccine", "visit_histo")]
    dags.append(DagChoice("tl-employee", "acme", "transform_and_load", "", ("employee",)))
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == "acme" else None)
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    monkeypatch.setattr(main.dag_catalogue, "dags_for",
                        lambda customers, resources=None, path=None: [c for c in dags if resources is None or set(c.resources) & set(resources)])
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [])
    monkeypatch.setattr(main.dag_catalogue, "known_dag", lambda customers, dag_id: dag_id in {c.dag_id for c in dags})
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: {"contract": {"employee"}, "employee": {"firm"}})
    monkeypatch.setattr(main.dag_source, "status", lambda *a, **k: {"local": True, "label": "acme_jalon_2", "commit": "abc", "repo": ""})
    monkeypatch.setattr(main.dag_watch, "watches", [run(3, "visit_histo", "en échec ou incomplet"), run(2, "employee", "vert"), run(1, "firm", "vert")])
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "")
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: None)
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, f"DAG   : {dag_id}\nStack : {env}", simulated=False))
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "chaines.json", main.dag_chains.launch))
    c = TestClient(main.app)
    c.cookies.set(main.INTERFACE_COOKIE, "cockpit")
    c.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap")
    c.d = d
    return c


def todo(html: str) -> list[tuple[str, str]]:
    """(bouton, titre) de chaque bande d'« À toi de jouer », dans l'ordre."""
    return re.findall(r'aria-label="([^":]+) : ([^"]+)"', html.split('id="ck-next-actions"', 1)[-1].split("<aside", 1)[0])


def injections(html: str) -> list[tuple[str, str]]:
    """(bouton, titre) de chaque ligne d'« Injections », dans l'ordre."""
    return re.findall(r'aria-label="([^":]+) : ([^"]+)"', html.split('id="ck-next-injections"', 1)[1].split('id="ck-running"', 1)[0])


def test_one_list_for_what_is_due_and_one_line_per_resource(client):
    page = client.get(EVERY).text
    assert todo(page) == [("Ouvrir", "Relancer le client"), ("Ouvrir", "Préparer la recette")]
    assert injections(page) == [("Lancer", "visit_histo"), ("Lancer", "contract"), ("Lancer", "vaccine"), ("Lancer", "employee"), ("Créer le DAG", "med_tag"), ("Lancer", "firm")]
    assert re.findall(r'<h1>([^<]+)</h1>|<h2 id="[^"]+">([^<]+)</h2>', page.split("</main>", 1)[0]) == [("À toi de jouer", ""), ("", "Injections"), ("", "Derniers runs")]  # rien ne tourne : pas de titre pour le dire
    assert "2 j de retard" in page and "1 sur 6 terminée<" in page and "1 terminée</summary>" in page  # une injection terminée se replie, à relancer au besoin
    assert f'href="{PAGE}/carte/suivi/3"' in page and "Lancer le jalon 1" in page
    for href in set(re.findall(r'data-ticket (?:class="[^"]*" )?href="([^"]+)"', page.split('id="ck-next-injections"', 1)[1])):
        assert client.get(href, headers={"HX-Request": "true"}).status_code == 200, href  # chaque bouton mène quelque part


def test_the_list_is_sorted_by_due_date_what_is_blocked_first(client):
    friday = date(2026, 11, 13)
    at = lambda days: friday + timedelta(days=days)
    cards = [ticket(1, "Sans date"), ticket(2, "Lundi", due=at(3)), ticket(3, "Dimanche", due=at(2)), ticket(5, "Aujourd'hui", due=at(0)),
             ticket(6, "En retard", due=at(-4)), ticket(7, "En retard de peu", due=at(-1)), ticket(8, "Porte un retour de demain", due=at(20))]
    refused = RetourRecette("R-04", "OPS - Vérifié et pas OK", ligne="Demain KO", due=at(1))
    client.d.actions = cards
    reply = retour(20, "Répondre demain", 8, due=at(1))
    pull = next_steps.pulls_to_read([SimpleNamespace(id=7, name="Corrige", pr_url="https://github.test/x/pull/12")], {})
    found = next_steps.agenda(client.d, cards=cards, exchanges_of={cards[6].ref: [reply]}, loose=[], retours=[refused], pulls=pull, ticket_url=main.ticket_url, today=friday)
    assert [(g.title, [x.title for x in g.steps]) for g in found] == [
        ("Aujourd'hui", ["En retard", "En retard de peu", "Aujourd'hui"]),  # les retards en tête
        ("Cette semaine", ["Demain KO", "Porte un retour de demain", "Dimanche"]),  # jusqu'à dimanche ; une carte compte à la plus proche échéance de ses retours
        ("Ensuite", ["Lundi", "Corrige", "Sans date"])]
    assert (found[1].steps[0].group, found[1].steps[0].button) == ("ko", "Traiter") and found[2].steps[1].tag == ("PR", "#12") and found[2].steps[1].button == "Relire"
    assert next_steps.agenda(client.d, cards=[], exchanges_of={}, loose=[], retours=[], ticket_url=main.ticket_url, today=friday) == []  # un groupe vide ne s'affiche pas


def retour(n: int, title: str, parent: int | None = None, **more) -> Action:
    more = {"status": "À faire", "retour_type": "Retour CDP"} | more
    return Action(title=title, notion_url=f"https://www.notion.so/x-{n:032x}", parent_ref=f"{parent:06X}" if parent else "", **more)


def test_the_replies_made_on_a_notion_card_are_shown_under_it(client):
    client.d.actions = ACTIONS + [retour(20, "Quels statuts ?", 8), retour(21, "Fichier manquant", 2, retour_type="Demande inté", owners=["Alex"]),
                                  retour(22, "Déjà répondu", 8, status="Terminé"), retour(23, "Sans parent"), retour(24, "Parent inconnu", 99)]
    page = client.get(PAGE).text
    # la carte, puis ses retours ouverts ; une carte d'injection aussi ; aucune n'est répétée plus bas. « Ouvrir » : on répond dans Notion, pas ici
    found = [title for button, title in todo(page) if button == "Ouvrir"]
    assert found[0] == "Relancer le client" and sorted(found) == sorted(["Relancer le client", "Préparer la recette", "Quels statuts ?", client.d.actions[1].title, "Fichier manquant", "Sans parent", "Parent inconnu"])
    assert found[found.index("Préparer la recette") + 1] == "Quels statuts ?" and found[found.index(client.d.actions[1].title) + 1] == "Fichier manquant"
    assert page.count('class="ck-strip is-kid"') == 2 and "à prendre · sans carte" in page and "à prendre · carte non lue" in page
    assert "<small>Demande</small><strong title=\"Inté\">Inté</strong>" in page and "<small>Retour</small><strong title=\"CDP\">CDP</strong>" in page
    assert "<small>Jalon</small><strong title=\"1\">1</strong>" in page  # la carte d'injection dit son jalon


def test_me_keeps_every_reply_of_my_cards_and_mine_on_the_cards_of_others(client, monkeypatch):
    monkeypatch.setattr(main, "_me", lambda: "Matthew")
    replies = [retour(20, "À moi", 8, owners=["Matthew"]), retour(21, "À Alex", 8, owners=["Alex"]), retour(22, "À prendre", 8),
               retour(23, "Libre"), retour(24, "Pris", owners=["Alex"]), retour(25, "Seul, à moi", owners=["Matthew"])]
    client.d.actions = ACTIONS + replies
    seen = lambda who: {t for _, t in todo(client.get(f"{PAGE}?qui={who}").text)}
    card = next(a for a in ACTIONS if a.ref == replies[0].parent_ref)
    assert seen("moi") == {card.title, "À moi", "Seul, à moi"}  # la carte d'un autre : ma sous-tâche seulement
    client.d.actions = [replace(a, owners=["Matthew"]) if a is card else a for a in ACTIONS] + replies
    assert seen("moi") == {card.title, "À moi", "À Alex", "À prendre", "Seul, à moi"}  # ma carte : toutes ses sous-tâches
    assert {"Libre", "Pris"} <= seen("tous")


def test_the_current_milestone_is_shown_without_a_choice(client):
    page = client.get(PAGE).text  # jalon 1 : le premier où il reste à faire
    assert injections(page) == [("Lancer", "contract"), ("Lancer", "employee"), ("Lancer", "firm"), ("Lancer", "visit_histo")] and "<small title=\"Terminé\">" in page and f"<strong>{J1}</strong>" in page
    refresh = re.search(r'id="ck-next-injections" class="ck-next" hx-get="([^"]+)"', page)[1]
    assert "jalon=1" in refresh and injections(client.get(refresh.replace("&amp;", "&")).text) == injections(page)
    client.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap|cockpit.jalon:tous")  # gardé du temps où tout était montré d'office
    assert f"<strong>{J1}</strong>" in client.get(PAGE).text
    everything = client.get(f"{PAGE}?qui=tous&jalon=toutes").text
    assert "<strong>Tous les jalons</strong>" in everything and ("Créer le DAG", "med_tag") in injections(everything) and "qui=tous&amp;jalon=toutes" in everything
    client.d.actions = [replace(a, status="Terminé") if a.milestone == J1 else a for a in ACTIONS]
    client.cookies.set(main.VIEWS_COOKIE, "dags.stack:snap|cockpit.jalon:1")  # le jalon gardé est fini : le suivant
    assert f"<strong>{J2}</strong>" in client.get(PAGE).text and f"<strong>{J1}</strong>" in client.get(f"{PAGE}?jalon=1").text


def test_the_chosen_milestone_narrows_the_dags_and_the_refresh_keeps_the_choice(client):
    page = client.get(f"{PAGE}?jalon=1").text
    assert ("Lancer", "vaccine") not in injections(page) and ("Lancer", "contract") in injections(page)
    refresh = re.search(r'id="ck-next-injections" class="ck-next" hx-get="([^"]+)"', page)[1].replace("&amp;", "&")
    again = client.get(refresh)
    assert again.status_code == 200 and injections(again.text) == injections(page) and 'hx-swap-oob="true">1 sur 6 terminée<' in again.text


def test_a_dag_to_look_at_stays_in_its_milestone(client, monkeypatch):
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "**MAPPING_X** · 3 valeurs · volumétrie 7\n" if w.id == 2 else "")  # employee : vert, avec une remarque
    shown = lambda jalon: injections(client.get(f"{PAGE}?jalon={jalon}").text)
    failed, noted, firm = ("Lancer", "visit_histo"), ("Lancer", "employee"), ("Lancer", "firm")
    assert shown(1) == [("Lancer", "contract"), noted, firm, failed]  # le DAG d'un autre jalon : replié en bas
    assert shown(2) == [failed, ("Lancer", "vaccine"), ("Créer le DAG", "med_tag"), noted, firm]
    page = client.get(EVERY).text
    assert injections(page)[0] == failed and injections(page).count(noted) == 1 and "à vérifier" not in page.lower()
    client.d.actions = [replace(a, status="Terminé") if a.resources == ["visit_histo"] else a for a in ACTIONS]
    assert shown(2)[0] == failed  # terminé dans Notion, mais son DAG a échoué : son jalon le montre encore


def test_a_stage_without_injections_reloads_a_page_that_still_asks_for_them(client):
    assert client.get(f"{PAGE}/a-faire/injections?etape=apres").headers["HX-Refresh"] == "true"
    assert "HX-Refresh" not in client.get(f"{PAGE}/a-faire/actions?etape=apres").headers  # « À toi de jouer » existe à toutes les étapes


def test_before_production_what_blocks_comes_first(client):
    client.d.actions = [*ACTIONS[:3], ACTIONS[3], ticket(9, "Accès au serveur", vigilance=True, due=date.today()), ticket(8, "Préparer la recette")]
    client.d.retours = [RetourRecette("R-01", "OPS - Vérifié et pas OK", "AMT")]
    page = client.get(f"{PAGE}?etape=mise-en-production").text
    assert "Ce qui bloque la prod <span>" in page and "<strong title=\"1 KO\">1 KO</strong>" in page
    assert [t for _, t in todo(page)] == ["AMT", "Accès au serveur"]  # les cartes ordinaires sont sur la page des actions


def test_a_stopped_chain_waits_for_you_and_its_dags_say_where_they_are(client):
    stopped = DagChain(4, "acme", "Acme", "snap", [Step("etl-visit_histo", "en échec", 3, "vert mais incomplet : 1 tâche en échec"), Step("etl-vaccine", SKIPPED)],
                       YESTERDAY, status="arrêtée", ended_at=datetime.now() - timedelta(hours=1))
    main.dag_chains.chains.append(stopped)
    assert stopped.paused
    page = client.get(PAGE).text
    waiting = page.split('id="ck-wait-title"', 1)[1].split('<h2 class="ck-group-title">', 1)[0]
    assert waiting.count("<small>Enchaînement</small><strong>#4</strong>") == 1 and "Des tâches ont échoué, la suite attend" in waiting and re.search("visit_histo sur snap · depuis [^·]+ · reste vaccine", waiting)
    assert waiting.index("Ne pas continuer") < waiting.index(">Continuer<") and "#4" not in page.split('id="ck-running"', 1)[1]  # une seule fois
    everything = client.get(EVERY).text
    assert [r for r in injections(everything) if r[1] in ("visit_histo", "vaccine")] == [("Lancer", "visit_histo"), ("Lancer", "vaccine")]  # une ligne chacun, à relancer seul
    again = replace(run(12, "visit_histo", "suivi en cours"), started_at=datetime.now())  # relancé seul après l'arrêt : c'est ce run qui compte
    main.dag_watch.watches.insert(0, again)
    page = client.get(EVERY).text
    assert ("En cours", "visit_histo") in injections(page) and "En cours sur snap · Jalon 2" in page and "En échec sur snap · enchaînement #4" not in page
    again.status = "vert"
    assert ("Lancer", "visit_histo") in injections(client.get(EVERY).text)
    assert "En échec sur snap · enchaînement #4" in everything and "Pas lancé · enchaînement #4" in everything


def test_a_launched_dag_keeps_its_line_with_its_state(client):
    first = run(9, "employee", "suivi en cours", progress={"total": 24, "finies": 15})
    main.dag_watch.watches.insert(0, first)
    main.dag_chains.chains.append(DagChain(7, "acme", "Acme", "snap", [Step("etl-firm", "vert", 1), Step("etl-employee", "en cours", 9), Step("etl-contract"),
                                                                      Step("etl-visit_histo", "en réparation", 3, repairs=1, repair_run=61)], datetime.now()))
    page = client.get(EVERY).text
    lines = [r for r in injections(page) if r[0] in ("En cours", "Suivre")]
    assert lines == [("En cours", "employee"), ("Suivre", "visit_histo"), ("Suivre", "contract")]  # ce qui tourne, ce qui se répare, ce qui attend
    assert "15/24 tâches sur snap · enchaînement #7" in page and "En attente · enchaînement #7" in page and "En réparation, 1 sur 2" in page
    assert f'href="{PAGE}/carte/suivi/9"' in page and f'href="{PAGE}/carte/agent/61"' in page
    main.dag_chains.chains.clear()
    client.d.actions = [replace(a, status="Terminé") if a.resources == ["employee"] else a for a in ACTIONS]
    assert ("En cours", "employee") in injections(client.get(EVERY).text)  # relancé seul, sur une injection déjà terminée dans Notion : visible aussi
    first.status, first.ended_at = "vert", datetime.now()
    assert ("En cours", "employee") not in injections(client.get(EVERY).text)


def relaunch_forms(html: str) -> dict[str, str]:
    """{DAG: environnement} de chaque « Lancer » direct de la page."""
    return dict(re.findall(r'ck-relaunch"[^>]*>\s*<input type="hidden" name="dag_id" value="([^"]+)"><input type="hidden" name="padoa_env" value="([^"]+)"', html))


def test_any_dag_already_run_here_can_be_launched_again(client, monkeypatch):
    launched = []
    monkeypatch.setattr(main.airflow, "trigger_dag", lambda dag_id, env, *a, **k: launched.append((dag_id, env)) or ActionResult(True, "parti", simulated=False))
    main.dag_watch.watches.append(run(11, "vaccine", "vert", env="recette"))  # jamais passé sur snap, et au jalon 2 : pas de ligne ici
    page = client.get(PAGE).text
    forms = {k: v for k, v in relaunch_forms(page).items() if k.startswith("etl-")}
    assert forms == {"etl-contract": "snap", "etl-employee": "snap", "etl-firm": "snap", "etl-visit_histo": "snap"}  # contract : jamais lancé ; firm : terminée dans Notion ; visit_histo : autre jalon
    assert 'hx-target="#ck-relaunch-out" hx-swap="beforeend"' in page  # à la suite d'un DAG qui attend l'ouverture de la base
    assert 'data-keep-open="a-faire-passes"' in page and "data-dag-form" not in re.search(r'<form class="dag-form ck-relaunch"[^>]*>', page)[0]  # sans confirmation
    alone = client.get(f"{PAGE}/a-faire/injections").text  # une page plus ancienne, sans cette zone, la reçoit avec la liste
    assert re.search(r'id="ck-relaunch-out"[^>]* hx-preserve></div>', alone)
    client.post("/actions/injection/acme", data={"dag_id": "etl-firm", "padoa_env": "snap", "card": "firm"})
    assert launched == [("etl-firm", "snap")]
    # parti : le bouton le dit, rien d'autre ; sur une carte, deux mots ; une simulation ou l'ancienne interface gardent leur texte
    monkeypatch.setattr(main.airflow, "trigger_dag", lambda dag_id, env, *a, **k: ActionResult(True, f"{dag_id} lancé sur {env} (run manual__1)", simulated=False, run_id="manual__1"))
    monkeypatch.setattr(main.dag_watch, "start", lambda *a, **k: run(39, "firm", "suivi en cours"))
    form = {"dag_id": "etl-firm", "padoa_env": "snap"}
    assert client.post("/actions/injection/acme", data=form | {"sur_le_bouton": "1"}).text == ""
    for said in (client.post("/actions/injection/acme", data=form).text, client.post("/actions/dag/etl-firm", data=form).text):
        assert "En cours sur snap" in said and "manual__1" not in said and "suivi #" not in said
    client.cookies.set(main.INTERFACE_COOKIE, "")
    assert "manual__1" in client.post("/actions/injection/acme", data=form).text
    client.cookies.set(main.INTERFACE_COOKIE, "cockpit")
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, "", kind=ALREADY_RUNNING))
    refused = client.post("/actions/injection/acme", data={"dag_id": "etl-firm", "padoa_env": "snap"}).text  # second clic, ou lancé hors de Jarvis
    assert "etl-firm tourne déjà" in client.post("/actions/dag/etl-firm", data={"padoa_env": "snap"}).text
    assert "etl-firm tourne déjà" in refused and launched == [("etl-firm", "snap")]


def test_a_dag_that_runs_or_waits_its_turn_is_not_launched_again(client):
    main.dag_watch.watches.insert(0, run(9, "firm", "suivi en cours"))
    main.dag_chains.chains.append(DagChain(7, "acme", "Acme", "snap", [Step("etl-firm", "en cours", 9), Step("etl-employee")], datetime.now()))
    assert set(relaunch_forms(client.get(EVERY).text)) == {"etl-contract", "etl-vaccine", "etl-visit_histo"}
    assert "Lancer sur snap" not in client.get(f"{PAGE}/carte/suivi/9").text and "Lancer sur snap" in client.get(f"{PAGE}/carte/suivi/2").text


def test_a_chain_stopped_elsewhere_is_not_launched_here_by_mistake(client):
    main.dag_chains.chains.append(DagChain(4, "acme", "Acme", "recette", [Step("etl-visit_histo", "en échec", 3), Step("etl-vaccine", SKIPPED)],
                                           YESTERDAY, status="arrêtée", ended_at=datetime.now() - timedelta(hours=1)))
    main.dag_chains.chains[0].steps[0].message = "vert mais incomplet : 1 tâche en échec"
    found = injections(client.get(EVERY).text)
    assert ("Suivre", "visit_histo") in found and ("Lancer", "visit_histo") in found  # sa ligne parle de recette ; son run de snap se relance, replié


def test_a_newer_run_seen_in_airflow_replaces_an_old_failure(client, monkeypatch):
    seen = {"etl-visit_histo": {"state": "success", "run_id": "manual__plus_recent", "env": "snap"}}
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: seen)
    assert ("Lancer", "visit_histo") in injections(client.get(EVERY).text)
    seen["etl-visit_histo"]["env"] = "recette"  # un run vert ailleurs ne dit rien de snap
    page = client.get(EVERY).text
    assert ("Lancer", "visit_histo") in injections(page) and f'href="{PAGE}/carte/suivi/3"' in page
    seen["etl-visit_histo"] = {"state": "failed", "run_id": "manual__plus_recent", "env": "snap"}  # échoué hors de Jarvis : pas de suivi à ouvrir
    assert re.search(rf'<a href="{PAGE}/dags">visit_histo</a><small title="En échec · lancé hors de Jarvis', client.get(EVERY).text)


def test_a_run_cleared_in_airflow_is_no_longer_a_failure(client, monkeypatch):
    seen = {"etl-visit_histo": {"state": "success", "run_id": "r3", "env": "snap"}}  # le run même du suivi, repris puis fini vert
    monkeypatch.setattr(main.airflow, "last_runs", lambda dag_ids: seen)
    assert [b for b, title in injections(client.get(EVERY).text) if title == "visit_histo"] == ["Lancer"]
    seen["etl-visit_histo"]["state"] = "running"
    assert [b for b, title in injections(client.get(EVERY).text) if title == "visit_histo"] == ["En cours"]  # relancé : sa ligne reste, avec son état


def test_a_green_run_with_missing_mappings_has_one_line(client, monkeypatch):
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "**MAPPING_X** · 3 valeurs · volumétrie 7\n" if w.id == 2 else "")
    page = client.get(PAGE).text
    assert [title for _, title in injections(page)].count("employee") == 1 and "1 mapping à compléter (3 valeurs)" in page


def test_me_keeps_the_ordinary_subtasks_of_my_cards(client, monkeypatch):
    monkeypatch.setattr(main, "_me", lambda: "Matthew")
    card = next(a for a in ACTIONS if a.title == "Préparer la recette")
    child = lambda n, title, **more: retour(n, title, 8, retour_type="", **more)
    client.d.actions = [replace(a, owners=["Matthew"]) if a is card else a for a in ACTIONS] + [
        child(20, "Paramétrer", teams=["OPS"], owners=["Alex"]), child(21, "À moi aussi", teams=["INTE"], status="En cours", owners=["Matthew"]),
        child(22, "Finie", status="Terminé")]
    page = client.get(f"{PAGE}?qui=moi").text
    assert todo(page) == [("Ouvrir", card.title), ("Ouvrir", "Paramétrer"), ("Ouvrir", "À moi aussi")]
    assert page.count('class="ck-strip is-kid"') == 2  # sous leur carte, une seule fois
    assert "Paramétrer" not in client.get(f"{PAGE}?etape=mise-en-production&qui=moi").text  # aucun retour : rien à montrer avant la prod
    left = [t for _, t in todo(client.get(f"{PAGE}?etape=apres&qui=moi").text)]
    assert left.count("À moi aussi") == 1 and left.index(card.title) < left.index("À moi aussi")  # « Reste ouvert » : pas répétée non plus


def test_me_changes_nothing_in_the_injections(client, monkeypatch):
    monkeypatch.setenv("JARVIS_NOTION_ME", "Camille")
    column = lambda who: client.get(f"{PAGE}/a-faire/injections?etape=construction&qui={who}").text.replace(f"qui={who}", "")
    assert column("moi") == column("tous") and "visit_histo" in column("moi")


def test_without_injection_cards_the_resources_of_the_client_are_listed(client):
    client.d.actions, client.d.resources = [], [ResourceInjection(name="contract"), ResourceInjection(name="med_tag")]
    assert [r for r in injections(client.get(PAGE).text) if r[1] != "visit_histo"] == [("Lancer", "contract"), ("Créer le DAG", "med_tag"), ("Lancer", "employee"), ("Lancer", "firm")]


def test_a_ticket_without_notion_reference_stays_in_the_list(client):
    client.d.actions = [ticket(9, "Sans adresse", due=date.today())]
    client.d.actions[0].notion_url = ""
    assert ("Ouvrir", "Sans adresse") in todo(client.get(PAGE).text)


def test_a_finished_milestone_is_not_offered_for_launch(client):
    client.d.actions = [replace(a, status="Terminé") if a.milestone == J1 else a for a in ACTIONS]
    assert "/carte/lancer-jalon/" not in client.get(f"{PAGE}?jalon=1").text and "/carte/lancer-jalon/2" in client.get(PAGE).text


def test_every_remaining_resource_is_listed_with_its_button(client, monkeypatch):
    ready, missing = [f"ready_{i}" for i in range(6)], [f"missing_{i}" for i in range(6)]
    client.d.actions = [injection(i, r, J1) for i, r in enumerate([*ready, *missing], 1)]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [
        DagChoice(f"etl-{r}", "acme", "etl", "", (r,)) for r in ready if resources is None or r in resources])
    page = client.get(PAGE).text
    assert injections(page) == [("Lancer", r) for r in ready] + [("Créer le DAG", r) for r in missing]
    assert "ck-rest" not in page  # rien à déplier


def test_a_long_kind_folds_so_the_next_ones_stay_in_sight():
    section = next_steps.Section("semaine", "autres", [next_steps.Step(str(i), "", "Traiter", "/") for i in range(next_steps.SHOWN + 2)])
    assert [s.title for s in section.first] == [str(i) for i in range(next_steps.SHOWN)] and [s.title for s in section.rest] == [str(next_steps.SHOWN), str(next_steps.SHOWN + 1)]


def verdicts(client, ref: int = 1, stack: str = "snap", more: str = "") -> dict[str, tuple[str, bool, bool, list[tuple[str, str]]]]:
    """{DAG: (verdict, coché, cochable, [(problème, bouton qui le règle)])}, dans l'ordre de la carte une fois les vérifications faites."""
    html = client.get(f"{PAGE}/jalon/{ref}/verifications?stack={stack}{more}").text
    found = {}
    for part in html.split('name="dag_id" value="')[1:]:
        dag, attrs = re.match(r'([^"]+)"([^>]*)>', part).groups()
        notes = [(re.search(r"<span>([^<]+)</span>", li)[1].replace("&#39;", "'"), (re.findall(r'class="(?:secondary|btn-link)"[^>]*>([^<]+)</', li) or [""])[0].replace("&#39;", "'"))
                 for li in re.findall(r'<li class="is-\w+">.*?</li>', part.split("</ol>", 1)[0], re.S)]
        found[dag] = (re.search(r'class="badge [^"]+">([^<]+)<', part)[1], "checked" in attrs, "disabled" not in attrs, notes)
    return found


def test_the_milestone_card_opens_at_once_then_checks_its_dags_in_the_advised_order(client, monkeypatch):
    asked = []
    ok = main.airflow.preview
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: asked.append((dag_id, env)) or ok(dag_id, env))
    card = client.get(f"{PAGE}/carte/lancer-jalon/1", headers={"HX-Request": "true"}).text
    assert re.findall(r"<code>([^<]+)</code>", card) == ["etl-employee", "etl-contract"]  # l'ETL, pas le transform & load ; contract a besoin d'employee
    assert f'hx-get="{PAGE}/jalon/1/verifications?stack=snap&injections=ressources" hx-trigger="load"' in card and "ck-run" not in card and not asked  # rien à lancer avant le verdict
    assert verdicts(client) == {"etl-employee": ("Déjà réussi", False, True, []), "etl-contract": ("Prêt", True, True, [])}
    assert sorted(asked) == [("etl-contract", "snap"), ("etl-employee", "snap")]
    checked = client.get(f"{PAGE}/jalon/1/verifications?stack=snap").text
    assert "</svg>Lancer sur snap</button>" in checked and "Réparer seul" in checked and "ordre conseillé par" in checked and "1 prêt<" in checked
    second = client.get(f"{PAGE}/carte/lancer-jalon/2", headers={"HX-Request": "true"}).text
    assert "med_tag" in second and f"{PAGE}/carte/creer-dags/2" in second  # sans DAG : dit, avec de quoi le créer
    assert client.get(f"{PAGE}/carte/lancer-jalon/99").status_code == client.get(f"{PAGE}/jalon/99/verifications?stack=snap").status_code == 404
    assert client.get(f"{PAGE}/jalon/1/verifications?stack=prod").status_code == 404
    assert "stack=recette&injections=ressources\" hx-trigger" in client.get(f"{PAGE}/carte/lancer-jalon/1?stack=recette", headers={"HX-Request": "true"}).text
    assert not main.dag_chains.chains  # vérifier ne lance rien


ABSENT = "absent de cet Airflow (client inactif ou erreur d'import ?)"


@pytest.mark.parametrize("loading, text, button", [
    (Loading(False, []), "pas chargé dans Airflow : acme n'est pas dans ses clients actifs", "Activer le client"),
    (Loading(True, ["acme/etl.py"]), "pas chargé dans Airflow, qui a des fichiers en erreur d'import : acme/etl.py", "Chercher la cause"),
    (Loading(None, []), f"etl-vaccine {ABSENT}", "Chercher la cause")])
def test_a_dag_airflow_does_not_know_comes_with_its_cause_and_a_way_out(client, monkeypatch, loading, text, button):
    ok, asked = main.airflow.preview, []
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(False, f"{dag_id} {ABSENT}", kind=MISSING) if dag_id == "etl-vaccine" else ok(dag_id, env))
    monkeypatch.setattr(main.airflow, "loading", lambda customer: asked.append(customer) or loading)
    found = verdicts(client, 2)
    assert found["etl-vaccine"] == ("Bloqué", False, False, [(text, button)]) and asked == ["acme"]
    assert found["etl-visit_histo"][1:3] == (True, True)  # les autres partent quand même


def test_the_ways_out_do_what_they_say(client, monkeypatch):
    done = []
    monkeypatch.setattr(main.airflow, "activate", lambda customer: done.append(customer) or ActionResult(True, "fait", simulated=False))
    monkeypatch.setattr(main.airflow, "loading", lambda customer: Loading(True, ["acme/etl.py"]))
    monkeypatch.setattr(main.claude, "launch_about", lambda text, title, about, category, *a, **k: done.append((title, about, category, text)) or ActionResult(False, "pas ici", simulated=True))
    assert "fait" in client.post(f"{PAGE}/activer-client", data={"client": "acme"}).text and done == ["acme"]
    assert "pas un client orchestrator" in client.post(f"{PAGE}/activer-client", data={"client": "autre"}).text and done == ["acme"]
    client.post(f"{PAGE}/debloquer-dag", data={"dag_id": "etl-vaccine", "padoa_env": "snap"})
    title, about, category, text = done[1]
    assert (about, category) == ("acme", launch_checks.CATEGORY) and "etl-vaccine" in title and "acme/etl.py" in text and "attends mon accord" in text and "aucun log" in text
    assert "inconnu" in client.post(f"{PAGE}/debloquer-dag", data={"dag_id": "etl-autre", "padoa_env": "snap"}).text and len(done) == 2


def test_an_airflow_that_does_not_answer_is_said_once_and_can_be_started_from_there(client, monkeypatch):
    asked = []
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: asked.append(dag_id) or ActionResult(False, "Airflow injoignable (http://x)", simulated=False))
    html = client.get(f"{PAGE}/jalon/1/verifications?stack=snap").text
    assert len(asked) == 1 and html.count("Airflow injoignable") == 1 and "Rien ne peut partir" in html and 'class="ck-run"' not in html
    assert 'hx-get="/airflow/local"' in html and "/reglages#AIRFLOW_BASE_URL" in html
    assert {v[:3] for v in verdicts(client).values()} == {("Non vérifié", False, False)}


@pytest.fixture
def chain(monkeypatch):
    """Un enchaînement qui note ses lancements ; chaque DAG lancé a un suivi en cours."""
    launched = []

    def launch(dag_id, env, slug, card):
        launched.append(dag_id)
        w = run(100 + len(launched), dag_id.removeprefix("etl-"), "suivi en cours", env)
        main.dag_watch.watches.insert(0, w)
        return ActionResult(True, "ok", simulated=False), w
    monkeypatch.setattr(main.dag_chains, "launch", launch)
    monkeypatch.setattr(main.dag_chains, "get_watch", main.dag_watch.get)
    return launched


def test_a_running_dag_is_waited_for_not_refused(client, chain):
    running = main.dag_watch.watches[1] = run(9, "employee", "suivi en cours")
    found = verdicts(client)
    assert found["etl-employee"] == ("En cours", True, True, [("tourne déjà sur snap : l'enchaînement attend sa fin, puis continue", "")])
    assert found["etl-contract"] == ("Prêt", True, True, [("partira après la fin de etl-employee, en cours (employee)", "")])
    # employee décoché : contract en a besoin, sa fin est attendue quand même
    said = client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-contract"]}).text
    made = main.dag_chains.chains[0]
    assert "fin de etl-employee → etl-contract" in said.replace("&#39;", "'") and not chain
    assert [(s.dag_id, s.status, s.watch_id, s.adopted) for s in made.steps] == [("etl-employee", "en cours", 9, True), ("etl-contract", "en attente", None, False)]
    running.status = "vert"
    main.dag_chains.watch_ended(running)
    assert chain == ["etl-contract"] and made.steps[0].status == "vert"


def test_a_waited_run_that_fails_stops_the_chain_without_repairing_it(client, chain, monkeypatch):
    repaired = []
    monkeypatch.setattr(main.dag_chains, "repairer", lambda *a: repaired.append(a) or (None, "", "non"))
    running = main.dag_watch.watches[1] = run(9, "employee", "suivi en cours")
    client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-employee", "etl-contract"], "reparer": "true"})
    made = main.dag_chains.chains[0]
    assert [s.dag_id for s in made.steps] == ["etl-employee", "etl-contract"]  # attendu une fois, pas relancé
    running.status = "en échec ou incomplet"
    main.dag_chains.watch_ended(running)
    assert not chain and not repaired and made.group == "ko" and made.steps[1].status == SKIPPED


def test_a_run_waited_for_only_to_avoid_overlap_does_not_stop_the_rest(client, chain):
    # le même DAG, sur un autre environnement : son échec là-bas ne dit rien d'ici
    running = main.dag_watch.watches[1] = run(9, "contract", "suivi en cours", "integration")
    states = lambda ids: {"etl-contract": {"state": "running", "run_id": running.run_id, "env": "integration"}}
    main.airflow.last_runs, before = states, main.airflow.last_runs
    try:
        client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-contract"]})
    finally:
        main.airflow.last_runs = before
    made = main.dag_chains.chains[0]
    assert [(s.watch_id, s.needed) for s in made.steps] == [(9, False), (None, True)] and not chain
    running.status = "en échec ou incomplet"
    main.dag_chains.watch_ended(running)
    assert chain == ["etl-contract"] and made.running


def test_a_dag_launched_a_few_seconds_ago_is_not_launched_twice(client, chain, monkeypatch):
    main.dag_watch.watches[:] = [run(9, "employee", "suivi en cours")]
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: {"etl-employee": {"state": "success", "run_id": "ancien", "env": "snap"}})  # relevé d'avant
    client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-employee"]})
    assert [(s.watch_id, s.adopted) for s in main.dag_chains.chains[0].steps] == [(9, True)] and not chain


def test_the_card_of_a_run_shows_the_chain_that_launched_it(client, chain):
    owner = main.dag_chains.start("acme", "Acme", "snap", ["etl-employee", "etl-contract"])
    watch = owner.steps[0].watch_id
    main.dag_chains.start("acme", "Acme", "snap", [Step("etl-employee", watch_id=watch, adopted=True), "etl-vaccine"])
    ended = main.dag_watch.get(watch)
    ended.status = "en échec ou incomplet"
    main.dag_chains.watch_ended(ended)
    assert main._watch_card(client.d, str(watch))["chain"] is owner


def test_an_airflow_too_slow_for_one_dag_does_not_make_it_missing(client, monkeypatch):
    ok = main.airflow.preview
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(False, "Airflow ne répond pas (http://x) après 20 s.", simulated=False) if dag_id == "etl-visit_histo" else ok(dag_id, env))
    monkeypatch.setattr(main.airflow, "loading", lambda customer: Loading(True, ["autre/etl.py"]))
    verdict, checked, possible, notes = verdicts(client, 2)["etl-visit_histo"]
    assert (verdict, checked, possible) == ("Non vérifié", False, True) and "ne répond pas" in notes[0][0]


def test_an_activation_airflow_refuses_says_which_right_is_missing(monkeypatch):
    source = AirflowSource("http://airflow.test", "u", "p")
    refused = SimpleNamespace(returncode=1, stdout="", stderr="HTTP 403 PATCH /api/v2/variables/active_clients: non")
    monkeypatch.setattr("jarvis.sources.airflow.subprocess.run", lambda *a, **k: refused)
    said = source.activate("acme")
    assert not said.ok and "active_clients" in said.message and "pause" not in said.message


def test_two_chains_can_wait_for_the_same_run(client, chain):
    running = main.dag_watch.watches[1] = run(9, "employee", "suivi en cours")
    for dag_id in ("etl-contract", "etl-vaccine"):
        main.dag_chains.start("acme", "Acme", "snap", [Step("etl-employee", watch_id=9, adopted=True), dag_id])
    running.status = "vert"
    main.dag_chains.watch_ended(running)
    assert sorted(chain) == ["etl-contract", "etl-vaccine"]


def test_a_run_finished_before_its_turn_does_not_hold_the_chain(client, chain):
    main.dag_chains.start("acme", "Acme", "snap", [Step("etl-employee", watch_id=2, adopted=True), "etl-contract"])  # le suivi 2 est déjà vert
    assert chain == ["etl-contract"]


def test_a_run_started_outside_jarvis_is_followed_then_waited_for(client, chain, monkeypatch):
    main.dag_watch.watches[:] = []
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: {"etl-employee": {"state": "running", "run_id": "ailleurs", "env": "snap"}})

    def follow(slug, name, customer, dag_id, run_id, env, card):
        w = replace(run(50, "employee", "suivi en cours", env), run_id=run_id)
        main.dag_watch.watches.insert(0, w)
        return w
    monkeypatch.setattr(main.dag_watch, "start", follow)
    client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-employee", "etl-contract"]})
    assert [(s.dag_id, s.watch_id) for s in main.dag_chains.chains[0].steps] == [("etl-employee", 50), ("etl-contract", None)] and not chain


def test_a_run_that_cannot_be_followed_does_not_drop_its_dag(client, chain, monkeypatch):
    main.dag_watch.watches[:] = []
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: {"etl-employee": {"state": "running", "run_id": "", "env": "snap"}})
    client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", "dag_id": ["etl-employee"]})
    assert chain == ["etl-employee"]


def test_launching_a_milestone_asks_nothing_and_always_launches_something(client):
    form = re.search(r'<form class="dag-form ck-launch"[^>]*>', client.get(f"{PAGE}/jalon/1/verifications?stack=snap").text)[0]
    assert "hx-confirm" not in form
    main.dag_watch.watches.append(run(12, "contract", "vert"))  # tout le jalon est vert : coché quand même, pour le relancer
    assert {k: v[:2] for k, v in verdicts(client).items()} == {"etl-employee": ("Déjà réussi", True), "etl-contract": ("Déjà réussi", True)}


def test_a_missing_need_can_be_launched_before(client):
    main.dag_watch.watches[:] = []
    client.d.actions = [replace(a, status="À faire") if a.resources == ["firm"] else replace(a, milestone=J2) if a.resources == ["contract"] else a for a in ACTIONS]
    # contract est au jalon 2 : employee et firm, au jalon 1, ne sont ni verts ni terminés
    assert verdicts(client, 2)["etl-contract"] == ("Prêt", True, True, [
        ("il lui faut employee, firm, pas encore terminées : sinon des lignes risquent de ne pas se lier", "Lancer les 2 avant")])
    html = client.get(f"{PAGE}/jalon/2/verifications?stack=snap").text
    more = re.search(r"verifications\?stack=snap&injections=ressources(&(?:amp;)?avec=etl-employee&(?:amp;)?avec=etl-firm)", html)[1].replace("&amp;", "&")
    found = verdicts(client, 2, more=more)
    order = [x for x in found if x in ("etl-firm", "etl-employee", "etl-contract")]
    assert order == ["etl-firm", "etl-employee", "etl-contract"] and found["etl-contract"] == ("Prêt", True, True, [])  # à leur place, avant lui


def test_a_dag_whose_need_is_blocked_can_still_be_launched_on_purpose(client, monkeypatch):
    main.dag_watch.watches[:] = []
    client.d.actions = [replace(a, status="À faire") if a.resources == ["firm"] else a for a in ACTIONS]
    ok = main.airflow.preview
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(False, f"etl-firm {ABSENT}", kind=MISSING) if dag_id == "etl-firm" else ok(dag_id, env))
    monkeypatch.setattr(main.airflow, "loading", lambda customer: Loading(True, []))
    found = verdicts(client)
    assert found["etl-firm"][0] == "Bloqué"
    assert found["etl-employee"] == ("Pas coché", False, True, [("il lui faut firm, et etl-firm est bloqué : règle-le d'abord, ou coche pour lancer quand même", "")])
    _, checked, possible, notes = found["etl-contract"]  # contract → employee → firm : retenu lui aussi
    assert not checked and possible and "etl-firm est bloqué" in notes[0][0]


def test_a_need_without_a_dag_leads_to_creating_it(client, monkeypatch):
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: {"vaccine": {"med_tag"}})
    assert verdicts(client, 2)["etl-vaccine"][3] == [("il lui faut med_tag, qui n'a pas de DAG : sinon des lignes risquent de ne pas se lier", "Créer son DAG")]


def test_a_need_planned_for_a_later_milestone_is_only_mentioned(client, monkeypatch):
    needs = {"contract": {"employee", "med_tag"}, "med_tag": {"vaccine", "site"}, "visit_histo": {"employee"}, "employee": {"site"}}
    monkeypatch.setattr(main.dag_catalogue, "dependencies", lambda path=None: needs)
    client.d.actions = ACTIONS + [injection(9, "site", "Jalon 10 : Centres")]
    # med_tag et vaccine sont au jalon 2, site au jalon 10 : rien à créer ni à lancer avant, et le DAG reste prêt
    assert verdicts(client)["etl-contract"] == ("Prêt", True, True, [
        ("lié aussi à des ressources prévues plus tard : med_tag, vaccine (jalon 2) ; site (jalon 10)", "")])
    # employee est vert : ce qu'il lui fallait ne compte plus pour visit_histo
    assert not [text for text, _ in verdicts(client, 2)["etl-visit_histo"][3] if "site" in text]
    needs["vaccine"] = {"site"}
    for early in (J1, J2, ""):  # prévue avant, dans ce jalon, ou on ne sait pas quand : un vrai manque
        client.d.actions = ACTIONS + [injection(9, "site", early)]
        assert verdicts(client, 2)["etl-vaccine"][3] == [("il lui faut site, qui n'a pas de DAG : sinon des lignes risquent de ne pas se lier", "Créer son DAG")]


def test_the_last_run_is_part_of_the_checks(client, monkeypatch):
    monkeypatch.setattr(main.cockpit, "missing_mappings", lambda watches, report: [cockpit.MissingMapping(n, 2, "", watches[0]) for n in ("a", "b", "c", "d")])
    assert verdicts(client, 2)["etl-visit_histo"] == ("Prêt", True, True, [
        ("dernier run en échec sur snap : s'il échoue encore, « Réparer seul » le confie à un agent", "Voir l'erreur"),
        ("mappings à compléter, vus au dernier run : a, b, c et 1 de plus", "Voir les mappings")])


def test_a_run_jarvis_cannot_follow_is_left_to_the_person(client, monkeypatch):
    monkeypatch.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, "⚠️ 1 run(s) déjà en cours pour ce DAG.", kind=ALREADY_RUNNING))
    verdict, checked, possible, notes = verdicts(client)["etl-contract"]
    assert (verdict, checked, possible) == ("Pas coché", False, True) and "attends sa fin, sinon l'enchaînement s'arrêtera sur ce DAG" in notes[0][0]


def test_two_dags_never_load_the_same_resource_at_once():
    states = {"etl-a": DagEntry("etl-a", "acme", "etl", "a", ("a",)), "etl-group": DagEntry("etl-group", "acme", "etl_group", "groupe g", ("a", "b"))}
    states["etl-group"].airflow = {"state": "running", "run_id": "x", "env": "snap"}
    d = Deployment(slug="acme", client="Acme", software="Uegar")
    of = lambda stack: launch_checks.check(d, [states["etl-a"]], states, {}, stack, [], 20).lines[0]
    assert [e.dag_id for e in of("snap").after] == ["etl-group"]
    assert not of("recette").after  # un autre environnement : rien ne se chevauche


def test_a_resource_only_in_the_documents_dag_still_needs_its_own(client, monkeypatch):
    monkeypatch.setattr(main.dag_catalogue, "ced_for", lambda customers, path=None: [{"customer": "acme", "dag_id": "acme-ced", "ressources": {"med_tag": []}}])
    assert ("Créer le DAG", "med_tag") in injections(client.get(EVERY).text)


def test_an_old_view_kept_by_the_browser_changes_nothing(client):
    client.cookies.set(main.VIEWS_COOKIE, "cockpit.vue:colonnes")  # « Affichage d'avant », gardé par un navigateur : il n'existe plus
    page = client.get(PAGE).text
    refresh = client.get(re.search(r'id="ck-next-injections" class="ck-next" hx-get="([^"]+)"', page)[1].replace("&amp;", "&"))
    assert "HX-Refresh" not in refresh.headers and injections(refresh.text) == injections(page)


def test_no_more_dags_are_checked_than_a_chain_takes():
    states = {r: DagEntry(r, "acme", "etl", r, (r,)) for r in "abc"}
    states["a"].airflow = {"state": "running", "run_id": "x", "env": "snap"}
    checks = launch_checks.check(Deployment(slug="acme", client="Acme", software="Uegar"), list(states.values()), states, {}, "snap", [], limit=1)
    assert [(x.entry.dag_id, x.checked) for x in checks.lines] == [("a", True), ("b", False), ("c", False)]



def test_a_milestone_with_one_dag_left_can_be_launched_but_never_in_prod(client, fake_airflow):
    send = lambda **data: client.post("/actions/chaine/acme", data={"padoa_env": "snap", "jalon": "1", **data}).text
    assert "Coche au moins un DAG" in send() and "jamais en prod" in send(padoa_env="prod", dag_id="etl-contract") and not main.dag_chains.chains
    assert "Enchaînement #1 lancé sur snap" in send(dag_id="etl-contract")
    assert [r.dag_id for r in fake_airflow.runs] == ["etl-contract"]


@pytest.mark.parametrize("raw, active", [('["acme", "autre"]', True), ("['autre']", False), ("[acme, autre]", True), ("", True), ("[]", False)])
def test_airflow_says_why_a_dag_is_missing(raw, active):
    def answer(request):
        if request.url.path.endswith("/variables/active_clients"):
            return httpx.Response(200, json={"key": "active_clients", "value": raw})
        return httpx.Response(200, json={"import_errors": [{"filename": "/opt/airflow/dags/acme/etl.py", "stack_trace": "secret"}]})
    source = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(answer))
    assert source.loading("acme") == Loading(active, ["acme/etl.py"])  # le nom du fichier, jamais la trace
    down = AirflowSource("http://airflow.test", "u", "p", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    assert down.loading("acme") == Loading(None, [])


@pytest.mark.parametrize("code, out, kind", [
    (0, "DAG   : etl-x\n⚠️ 1 run(s) déjà en cours pour ce DAG.\n", ALREADY_RUNNING), (0, "DAG   : etl-x\n", ""),
    (1, "HTTP 404 GET /api/v2/dags/etl-x: {}", MISSING), (1, "⛔ etl-x n'est plus chargé par Airflow (is_stale) : le run resterait en attente.", MISSING),
    (1, "HTTP 500 GET /api/v2/dags/etl-x: {}", ""), (1, "🔌 Airflow injoignable", "")])
def test_a_preview_says_what_it_learned_about_the_dag(monkeypatch, code, out, kind):
    monkeypatch.setattr("jarvis.sources.airflow.subprocess.run", lambda *a, **k: SimpleNamespace(returncode=code, stdout="" if code else out, stderr=out if code else ""))
    assert AirflowSource("http://airflow.test", "u", "p").preview("etl-x", "snap").kind == kind


def test_the_actions_column_does_not_read_airflow(client, monkeypatch):
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: pytest.fail("Airflow lu pour rien"))
    assert client.get(f"{PAGE}/a-faire/actions").status_code == 200


# ---- Cartes d'injection sans ressource liée : aucun DAG ne les traite, mais elles restent à faire.

def unlinked(n: int, title: str, milestone: str, **more) -> Action:
    return replace(injection(n, "x", milestone), title=title, resources=[], **more)


def test_an_injection_card_without_a_linked_resource_has_its_line_and_no_launch(client):
    client.d.actions = [unlinked(30, "Reprise des plannings", J1, due=date.today() - timedelta(days=1)), unlinked(31, "Déjà fait", J1, status="Terminé"), *ACTIONS[3:6]]
    page = client.get(PAGE).text  # le jalon 1 n'a plus que cette carte à faire
    column = page.split('id="ck-next-injections"', 1)[1].split('id="ck-running"', 1)[0]
    assert f"<strong>{J1}</strong>" in page and ("Ouvrir", "Reprise des plannings") in injections(page) and ("Ouvrir", "Déjà fait") not in injections(page)
    assert "Aucune ressource" not in column and "Sans ressource liée" in column and 'class="ck-when is-late">1 j de retard' in column
    assert f"{PAGE}/ticket/action/00001E" in column
    assert "/carte/lancer-jalon/" not in page  # aucun DAG à lancer dans ce jalon
    everything = client.get(EVERY).text  # tous les jalons : elle vient après les ressources à lancer, et « Lancer » vise le jalon qui a des DAGs
    assert ("Ouvrir", "Reprise des plannings") in injections(everything) and "/carte/lancer-jalon/2" in everything
    card = client.get(f"{PAGE}/carte/lancer-jalon/1", headers={"HX-Request": "true"}).text
    assert "Sans ressource liée" in card and "Reprise des plannings" in card and "Déjà fait" not in card


def test_the_milestone_menu_counts_the_lines_it_opens(client):
    client.d.actions = [injection(1, "contract", J1), unlinked(30, "Plannings", J1), unlinked(31, "Courriers", J1)]
    page = client.get(PAGE).text
    assert "3 à faire</small></a>" in page  # une ressource et deux cartes sans ressource : trois lignes
    assert [t for b, t in injections(page) if b == "Ouvrir"] == ["Courriers", "Plannings"]


def test_the_groups_view_shows_the_cards_without_a_resource_too(client):
    client.d.actions = [unlinked(30, "Reprise des plannings", J1), *ACTIONS[3:6]]
    page = client.get(f"{PAGE}?jalon=1&injections=groupes").text
    column = page.split('id="ck-next-injections"', 1)[1].split('id="ck-running"', 1)[0]
    assert "Sans ressource liée" in column and "Reprise des plannings" in column
    assert "Reprise des plannings" not in client.get(f"{PAGE}?jalon=2&injections=groupes").text


def test_me_keeps_the_injection_cards_without_a_resource(client, monkeypatch):
    monkeypatch.setattr(main, "_me", lambda: "Alex Martin")
    client.d.actions = [unlinked(30, "À moi", J1, owners=["Alex Martin"]), unlinked(31, "À Sam", J1, owners=["Sam Petit"])]
    found = [t for _, t in injections(client.get(f"{PAGE}?qui=moi&jalon=toutes").text)]
    assert "À moi" in found and "À Sam" in found


def test_when_nothing_waits_the_screen_says_it_and_shows_what_comes_next(client):
    client.d.actions = [a for a in client.d.actions if a.injection]
    client.d.retours, client.d.milestones = [], {"recette_1": date.today() + timedelta(days=5)}
    client.d.actions[0].due = date.today()  # une carte à finir avant le jalon
    page = client.get(PAGE).text
    calm = page.split("Rien ne t'attend.", 1)[1].split("<aside", 1)[0]
    assert "La suite</h2>" in calm and 'name="dag_id"' in calm and ">J-5</strong>" in calm and "/carte/jalon/recette_1" in calm
    assert "Rien ne t'attend." in client.get(f"{PAGE}/a-faire/actions").text  # la relecture aussi
    client.d.actions += [replace(client.d.actions[0], title="Une action", injection=False, resources=[], teams=["INTE"], status="À faire", notion_url="https://www.notion.so/x-" + "f" * 32)]
    assert "Rien ne t'attend." not in client.get(PAGE).text


def test_the_outcome_of_a_run_has_the_same_words_everywhere():
    assert [cockpit.run_word(w) for w in ("vert", "en échec ou incomplet", "arrêtée à l'étape 2", "DAG arrêté", "terminée", "base fermée")] == [
        "réussi", "en échec", "arrêté à l'étape 2", "arrêté", "réussi", "base fermée"]
    assert cockpit.run_word("vert mais incomplet : 1 tâche en échec") == "incomplet : 1 tâche en échec"
    stopped = DagWatch(1, "acme", "Acme", "acme", "etl-firm", "r", "snap", "", datetime.now(), RUN_STOPPED)
    assert cockpit.run_issue("ko", stopped) == ("other", "Arrêté par toi") and cockpit.run_issue("ko")[1] == "En échec"  # l'arrêter n'est pas un échec
    assert [cockpit.dag_name(x) for x in ("acme-etl-visit_histo", "acme_transform_and_load_firm", "acme-etl_group-medical", "autre")] == ["visit_histo", "firm", "medical", "autre"]


def test_what_runs_shows_at_every_stage(client, monkeypatch):
    stage = f"{PAGE}?etape=cadrage"
    assert 'id="ck-running"' not in client.get(stage).text  # rien ne tourne : pas de bloc vide pendant la mise en place
    monkeypatch.setattr(main.dag_watch, "watches", [run(9, "contract", "suivi en cours")])
    page = client.get(stage).text
    assert 'id="ck-running"' in page and "/agents/suivis/9/arreter-dag" in page.split('id="ck-running"', 1)[1]  # et s'arrête d'ici


def test_a_dag_already_run_tells_its_last_run_not_an_older_one_followed_by_jarvis(client, monkeypatch):
    """Arrêté depuis Jarvis, puis relancé ailleurs et réussi : la ligne dit « Réussi », comme la page des DAGs."""
    monkeypatch.setattr(main.dag_watch, "watches", [run(5, "vaccine", RUN_STOPPED)])
    line = lambda: client.get(f"{PAGE}/a-faire/injections?jalon=1&stack=snap").text.split("déjà passé")[1]
    assert "Arrêté par toi" in line()
    monkeypatch.setattr(main.airflow, "last_runs", lambda ids: {"etl-vaccine": {"state": "success", "env": "snap", "run_id": "ailleurs", "at": datetime.now().astimezone().isoformat()}})
    assert "Réussi" in line() and "Arrêté par toi" not in line()
