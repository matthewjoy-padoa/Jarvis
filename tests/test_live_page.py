"""Ce qui se passe dans une page ouverte : elle se relit, on y clique deux fois, on y écrit. Sans navigateur : les attributs et
les réponses dont dépendent les scripts (static/*.js) ; les parcours entiers ont été rejoués dans Chrome."""

import re
import threading
from datetime import datetime
from html import unescape

import pytest
from test_group_view import grouped  # noqa: F401 : le même client, avec des groupes de ressources
from test_next_steps import PAGE, client  # noqa: F401 : l'écran d'un client fictif

from jarvis import main
from jarvis.sources.claude_runner import AgentRun, Ask
from jarvis.sources.client_db import State
from jarvis.sources.dag_chain import SKIPPED, TO_VALIDATE, DagChain, Step

NOW = datetime(2026, 11, 12, 10, 0)
OTHER = "dags.stack:integration"  # une autre stack, choisie depuis dans une carte ou un autre onglet


def envs(html: str) -> set[str]:
    """Les environnements où partiraient les « Lancer » de ce morceau de page."""
    return set(re.findall(r'name="padoa_env" value="([^"]+)"', html))


def reread(html: str, column: str) -> str:
    """L'adresse que la colonne relit toutes les dix secondes."""
    return unescape(re.search(rf'id="ck-next-{column}" class="ck-next" hx-get="([^"]+)"', html)[1])


def agent(run_id: int, status: str = "en cours", **more) -> AgentRun:
    return AgentRun(**{"id": run_id, "slug": "_libre", "client": "Libre", "subject": "x", "branch": "", "prompt": "brief", "started_at": NOW, "status": status, **more})


# --- L'environnement lancé est celui que l'écran affiche -------------------------------------------------------------

@pytest.mark.parametrize("view", ["ressources", "groupes"])
def test_a_reread_list_launches_on_the_environment_the_screen_shows(grouped, view):  # noqa: F811
    c = grouped
    page = c.get(f"{PAGE}?jalon=toutes&injections={view}").text
    assert "Environnement <strong>snap</strong>" in page
    c.cookies.set(main.VIEWS_COOKIE, OTHER)  # l'écran, lui, affiche toujours snap
    first = c.get(reread(page, "injections")).text
    assert envs(first) == {"snap"} and "sur integration" not in first
    assert envs(c.get(reread(first, "injections")).text) == {"snap"}  # et la relecture suivante aussi
    assert "Environnement <strong>integration</strong>" in c.get(PAGE).text  # le choix reste gardé d'une page à l'autre
    assert "prod" not in envs(c.get(reread(page, "injections").replace("stack=snap", "stack=prod")).text)


def test_launching_the_milestone_opens_on_the_environment_of_the_screen(client):  # noqa: F811
    link = unescape(re.search(r'href="([^"]+/carte/lancer-jalon/[^"]+)"', client.get(PAGE).text)[1])
    client.cookies.set(main.VIEWS_COOKIE, OTHER)
    assert "/verifications?stack=snap" in client.get(link, headers={"HX-Request": "true"}).text


def test_a_launch_waiting_for_the_base_says_where_it_will_go(client, monkeypatch):  # noqa: F811
    # la liste « Stack » de la carte a pu changer entre-temps : le bloc renvoie la demande de départ, il dit laquelle
    form = {"dag_id": "etl-firm", "padoa_env": "snap", "card": "firm"}
    monkeypatch.setattr(main.client_config, "load", lambda slug, *a: main.client_config.ClientConfig(slug="acme", client="Acme", page_id="0" * 32, db_name="base-acme", db_port=15999))
    for state in (State(), State("ouverture")):
        monkeypatch.setattr(main, "_base_check", lambda d, opening=False, state=state: ("La base de Acme est fermée.", state))
        assert "<code>etl-firm</code> sur snap" in client.post("/actions/injection/acme", data=form).text


def test_a_stopped_chain_says_where_its_dags_will_go(client):  # noqa: F811
    main.dag_chains.chains.append(DagChain(1, "acme", "Acme", "integration", [Step("etl-firm", TO_VALIDATE), Step("etl-vaccine", SKIPPED)], datetime.now(), "arrêtée", datetime.now()))
    confirms = re.findall(r'hx-post="/agents/chaines/1/\w+"[^>]*hx-confirm="([^"]+)"', client.get(f"{PAGE}/a-faire/actions").text)
    assert "firm sur integration" in client.get(PAGE).text and len(confirms) == 2 and all("sur integration" in c for c in confirms)  # l'écran est sur snap


# --- Un second clic, une seconde Entrée ------------------------------------------------------------------------------

def test_every_launch_form_of_a_card_ignores_a_second_click():
    card = (main.HERE / "templates" / "_cockpit_card.html").read_text(encoding="utf-8")
    forms = re.findall(r'<form class="dag-form[^>]*>', re.sub(r"\{\{.*?\}\}", "", card, flags=re.S))
    assert len(forms) >= 7 and [f for f in forms if "hx-disabled-elt=" not in f] == []


def test_a_message_to_claude_is_sent_once(client):  # noqa: F811
    assert re.search(r'<form class="cl-composer"[^>]* hx-sync="this:drop"', client.get("/claude").text)
    main.claude.runs[:] = [agent(5, "terminé", ended_at=NOW, category="discussion")]
    assert re.search(r'<form class="agent-say"[^>]* hx-sync="this:drop"', client.get("/agents/5").text)


def test_claude_can_be_stopped(client, monkeypatch):  # noqa: F811
    """Le bouton est dans le formulaire du message : il héritait d'un « bouton à désactiver » introuvable chez lui, et htmx plantait."""
    monkeypatch.setattr(main.claude, "runs", [agent(70, category="discussion")])
    assert 'hx-disabled-elt="this"' in re.search(r'<button[^>]*cl-stop[^>]*>', client.get("/claude/70").text)[0]


def test_a_second_report_for_the_same_client_is_refused_while_one_works(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.claude, "runs", [])
    monkeypatch.setattr(main.claude, "_start", lambda run: setattr(run, "status", "en cours"))
    monkeypatch.setattr(main.log_mask, "vocabulary", lambda *a: both.wait(1) or {})  # le temps de masquer les rapports
    both, answers = threading.Event(), []
    ask = lambda: answers.append(client.post(f"{PAGE}/rapport-dags", data={"padoa_env": "snap"}).text)  # noqa: E731
    clicks = [threading.Thread(target=ask) for _ in range(2)]
    [t.start() for t in clicks], [t.join() for t in clicks]
    assert len(main.claude.runs) == 1 and sorted("déjà" in a for a in answers) == [False, True]
    main.claude.runs[0].status = "terminé"
    ask()
    assert len(main.claude.runs) == 2 and "Agent lancé" in answers[-1]


# --- Une relecture ne referme rien et n'efface rien ------------------------------------------------------------------

def folds(html: str) -> list[str]:
    """Les blocs dépliables d'un morceau relu : leur clé, « - » quand une relecture les refermerait."""
    return [m[1] if (m := re.search(r'data-keep-open="([^"]+)"', tag)) else "-" for tag in re.findall(r"<details[^>]*>", html)]


def test_what_claude_asks_stays_unfolded_while_it_is_read(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.claude, "runs", [agent(50, about="acme", category=main.dag_report.CATEGORY)])
    monkeypatch.setattr(main.claude, "pending", lambda run: [Ask("a1", "Bash", {"command": "make build"}, [])])
    on_page, in_card = (folds(client.get(f"{PAGE}/autorisations{q}").text) for q in ("", "?carte=1"))
    assert on_page and in_card and "-" not in on_page + in_card and on_page != in_card  # les deux peuvent être affichés ensemble


def test_the_past_of_an_agent_stays_unfolded_while_it_works(client, monkeypatch):  # noqa: F811
    done = {"status": "terminé", "started_at": NOW, "ended_at": NOW, "summary": "Compte rendu", "answer": "ok", "next": "reponse"}
    monkeypatch.setattr(main.claude, "runs", [agent(60, branch="b", category="retour", passages=[done, done], prompt="x" * 1300)])
    for page in ("/agents/60/journal", "/claude/60/fil"):
        found = folds(client.get(page).text)
        assert found and "-" not in found and len(set(found)) == len(found), page


def test_a_run_log_keeps_its_scroll(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main.dag_watch, "log", lambda w: "ligne")
    [box] = re.findall(r"<pre [^>]*watch-scroll[^>]*>", client.get("/agents/suivis/3/journal").text)
    assert 'data-keep-scroll="journal"' in box


def test_a_refused_chain_answers_outside_the_rows_that_are_reread(client):  # noqa: F811
    for stopped, message in ((TO_VALIDATE, "une question"), ("en échec", "vert mais incomplet")):
        main.dag_chains.chains[:] = [DagChain(1, "acme", "Acme", "snap", [Step("etl-firm", stopped, message=message), Step("etl-vaccine", SKIPPED)], datetime.now(), "arrêtée", datetime.now())]
        waiting = client.get(f"{PAGE}/a-faire/actions").text
        forms = re.findall(r'<form hx-post="/agents/chaines/1/[^>]*>', waiting)
        assert len(forms) == 2 and all('hx-target="#ck-wait-out" hx-swap="beforeend"' in f for f in forms)
        assert re.search(r'id="ck-wait-out"[^>]* data-results hx-preserve', waiting)  # la relecture ne l'efface pas
        assert "!this.querySelector('form.htmx-request')" in re.search(r'id="ck-next-actions"[^>]*hx-trigger="([^"]+)"', waiting)[1]  # ni ne retire le formulaire qui attend


def test_the_page_scripts_agree_with_the_templates(client):  # noqa: F811
    page = client.get(PAGE).text
    assert "htmx:beforeOnLoad" in page  # base.html : rechargement retenu pendant une saisie
    calm = client.get("/static/calm.js").text
    assert "[data-keep-scroll]" in calm and "details[data-keep-open]" in calm  # défilement et blocs dépliés gardés
    drawer, errors = client.get("/static/drawer.js").text, client.get("/static/errors.js").text
    assert ".base-first.is-opening" in drawer and "drawer-waiting" in drawer  # le lancement qui attend sa base survit à une autre carte
    for panel in ("claude-body", "notes-body", "todo-body"):
        assert f'id="{panel}"' in page and f"#{panel}" in errors
    assert "Impossible de charger" in errors


# --- Clavier (calm.js, base.html) : les parcours ont été rejoués dans Chrome --------------------------------------------

@pytest.mark.parametrize("interface", ["cockpit", "classique"])
def test_the_keyboard_starts_with_the_content_and_knows_its_shortcuts(client, interface):  # noqa: F811
    client.cookies.set("jarvis_interface", interface)
    page = client.get(PAGE).text
    body = page[page.index("<body"):]
    assert body.index('class="skip" href="#contenu"') == min(m.start() for m in re.finditer('class="', body))  # le premier arrêt
    assert body.index('id="contenu" tabindex="-1"') < body.index("<main>")
    assert 'id="announce" role="status"' in body
    assert page.index("/static/calm.js") < page.index("/static/drawer.js")  # il voit Échap et les relectures avant les autres
    keys = page[page.index('<dialog id="keys"'):page.index("</dialog>", page.index('<dialog id="keys"'))]
    assert ("Ma todo" in keys) == (interface == "cockpit") == ("/static/todo.js" in page)  # rien que des raccourcis qui marchent
    for key, script in (("c", "claude"), ("n", "notes"), ("&gt;", "palette"), ("/", "palette"), ("?", "calm")):
        assert f"<kbd>{key}</kbd>" in keys and f'"{unescape(key)}"' in client.get(f"/static/{script}.js").text


def test_every_window_and_panel_of_the_page_is_known_to_the_keyboard(client):  # noqa: F811
    """Échap et « inert » reposent sur les classes que posent les scripts et sur les boutons « Fermer » des gabarits."""
    page, calm = client.get(PAGE).text, client.get("/static/calm.js").text
    for name, script in (("palette-open", "palette"), ("drawer-open", "drawer"), ("rail-open", "rail")):
        assert f'"{name}"' in calm and f'"{name}"' in client.get(f"/static/{script}.js").text
    for panel, close in (("claude-panel", "data-claude-close"), ("notes", "data-notes-close"), ("todo", "data-todo-close")):
        assert f'id="{panel}"' in page and close in page and f"#{panel}" in calm and f"[{close}]" in calm


def test_the_old_interface_says_how_to_come_back(client):  # noqa: F811
    client.cookies.set("jarvis_interface", "classique")
    page = client.get(PAGE).text
    client.cookies.set("jarvis_interface", "cockpit")
    assert "« Ancienne version », dans son menu Réglages" in page and "Ancienne version</button>" in client.get(PAGE).text
