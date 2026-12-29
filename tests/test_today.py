"""Journal des changements, page « Aujourd'hui », « Quoi de neuf » et injections regroupées par ressource."""

import json
import re
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Action, Deployment, RetourRecette
from jarvis.sources.journal import changes_since
from jarvis.sync_notion import append_journal, diff_caches

R = "https://app.notion.com/" + "a" * 32
C = "https://app.notion.com/" + "c" * 32


def test_diff_caches_notes_status_and_text_changes():
    before = {R: {"url": R, "statut": "À faire", "commentaire_client": "Il manque des visites", "analyse": None}}
    after = {R: {"url": R, "statut": "OPS - Vérifié en SNAP", "commentaire_client": "Il manque des visites", "analyse": "Filtre trop strict"},
             C: {"url": C, "statut": "À faire"}}
    events = diff_caches(before, after, "recette", "2026-11-06T09:00:00")
    assert {(e["type"], e.get("champ")) for e in events} == {("modifie", "statut"), ("modifie", "analyse"), ("nouveau", None)}
    status = next(e for e in events if e.get("champ") == "statut")
    assert (status["avant"], status["apres"]) == ("À faire", "OPS - Vérifié en SNAP")
    assert diff_caches(None, after, "recette", "x") == []  # premier passage : pas d'historique
    assert [e["type"] for e in diff_caches(after, {}, "recette", "x")] == ["supprime", "supprime"]


def test_unchanged_or_equivalent_values_are_not_events():
    row = {"url": R, "statut": "À faire", "vigilance": "__NO__", "deadline": None}
    assert diff_caches({R: row}, {R: {**row, "vigilance": False, "deadline": ""}}, "actions", "x") == []


def test_journal_keeps_60_days(tmp_path):
    old = (datetime.now() - timedelta(days=61)).isoformat(timespec="seconds")
    (tmp_path / "journal.json").write_text(json.dumps([{"quand": old, "base": "actions", "url": C, "type": "nouveau"}]))
    append_journal(tmp_path, [{"quand": datetime.now().isoformat(timespec="seconds"), "base": "actions", "url": C, "type": "nouveau"}])
    assert len(json.loads((tmp_path / "journal.json").read_text())) == 1


@pytest.fixture
def acme(tmp_path):
    today = date.today()
    d = Deployment(
        slug="acme", client="Acme", software="Uegar",
        milestones={"deploiement": today + timedelta(days=10)},
        actions=[
            Action(title="Injection des firms", injection=True, status="En cours", injection_status="Vérification KO recette", resources=["firm"], notion_url=C),
            Action(title="Injection des firms (lot 2)", injection=True, status="Terminé", resources=["firm"]),
            Action(title="Injection des visites", injection=True, status="À faire", resources=["visit_histo"]),
            Action(title="Préparer le COPIL", status="À faire", due=today - timedelta(days=2)),
        ],
        retours=[RetourRecette(id="0001AB", data_type="Adhérents", status="À faire", due=today, notion_url=R)],
    )
    deployments_dir = tmp_path / "deploiements"
    (tmp_path / "notion" / "acme").mkdir(parents=True)
    events = [
        {"quand": (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds"), "base": "recette", "url": R,
         "type": "modifie", "champ": "statut", "avant": "Non vérifié", "apres": "À faire"},
        {"quand": (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds"), "base": "recette", "url": R,
         "type": "modifie", "champ": "commentaire_client", "avant": "Ancien texte", "apres": "Nouveau texte"},
        {"quand": (datetime.now() - timedelta(days=3)).isoformat(timespec="seconds"), "base": "actions", "url": C,
         "type": "modifie", "champ": "statut_injection", "avant": "A faire", "apres": "Vérification KO recette"},
    ]
    (tmp_path / "notion" / "acme" / "journal.json").write_text(json.dumps(events))
    return d, deployments_dir


def test_changes_since_are_linked_to_retours_and_cards(acme):
    d, deployments_dir = acme
    changes = changes_since(d, deployments_dir, datetime.now() - timedelta(days=1))
    assert [c.verb for c in changes] == ["statut", "commentaire client modifié"]
    assert changes[0].label == "Retour 0001AB · Adhérents" and changes[0].link == "/deploiements/acme/ticket/retour/0001AB"
    assert len(changes_since(d, deployments_dir, datetime.now() - timedelta(days=7))) == 3


@pytest.fixture
def app(acme, monkeypatch):
    d, deployments_dir = acme
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == "acme" else None)
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    monkeypatch.setattr(main, "settings", type(main.settings)(**{**main.settings.__dict__, "deployments_dir": deployments_dir}))
    return TestClient(main.app)


def test_today_page(app):
    html = app.get("/").text
    assert "Accueil" in html and "Préparer le COPIL" in html and "Retour 0001AB" in html  # en retard, aujourd'hui
    assert "Injections KO <span class=\"muted\">· 0</span>" in html  # « Statut » n'a pas de KO : la colonne d'injection ne compte pas
    assert "Déploiement" in html and "J-10" in html  # prochain jalon
    assert 'hx-get="/quoi-de-neuf"' in html


def test_whats_new_fragment(app):
    since = (datetime.now() - timedelta(days=1)).isoformat()
    html = app.get(f"/quoi-de-neuf?depuis={since}").text
    assert "<strong>1 élément modifié</strong>" in html  # le retour : statut et commentaire sur une seule ligne
    assert html.count('class="wn-item"') == 1 and "Non vérifié" in html
    assert 'class="badge g-todo">À faire' in html and "Commentaire client" in html
    # seulement ce qui a été ajouté, précédé d'un « + » vert ; ni le texte retiré ni le contexte
    assert '<span class="wn-plus" aria-label="ajouté">+</span>Nouveau</p>' in html and "Ancien" not in html
    week = app.get(f"/quoi-de-neuf?depuis={(datetime.now() - timedelta(days=7)).isoformat()}").text
    assert "<strong>2 éléments modifiés</strong>" in week and week.count('class="wn-day"') == 2


def test_injections_grouped_by_resource(acme):
    d, _ = acme
    blocks = d.injection_blocks
    assert [b["label"] for b in blocks] == ["firm", "visit_histo"]  # le bloc en cours d'abord
    assert blocks[0]["counts"] == {"todo": 0, "in_progress": 1, "ko": 0, "done": 1} and blocks[0]["id"] == "firm"  # d'après « Statut »


def test_grouped_view_is_the_default(app):
    html = app.get("/deploiements/acme/injections").text
    assert '<li class="inj-row" id="acme-firm" data-group="in_progress" data-inj-row>' in html  # une ligne par ressource, la plus avancée en haut
    assert html.index('id="acme-firm"') < html.index('id="acme-visit_histo"')
    assert "En cours · 2 cartes" in html and "Vérification KO recette" not in html  # le « Statut », pas le statut d'injection
    assert "Répartition des injections" not in html and "data-inj-stack" in html  # ni graphique ni bloc : la liste, et la stack en haut
    assert 'id="acme-firm"' not in app.get("/deploiements/acme/injections?vue=liste").text


def test_actions_tab_has_a_multi_team_filter(app, acme):
    d, _ = acme
    d.actions.append(Action(title="Préparer le support", status="À faire", due=date.today(), teams=["INTE", "OPS"]))
    html = app.get("/deploiements/acme/actions?tous=true").text
    assert '<th data-filter="equipe" data-multi>Équipe</th>' in html
    assert 'data-values="INTE|OPS"' in html and '<span class="team team-ops">OPS</span>' in html
    assert 'data-values="Sans équipe"' in html



def test_changes_are_grouped_by_item_and_day(acme):
    from jarvis.sources.journal import group_changes
    d, deployments_dir = acme
    days = group_changes(changes_since(d, deployments_dir, datetime.now() - timedelta(days=7)))
    assert days[0][0] == "Aujourd'hui" and len(days) == 2
    retour = days[0][1][0]
    assert retour.label == "Retour 0001AB · Adhérents" and len(retour.changes) == 2
    assert [c.field for c in retour.status_changes] == ["statut"] and [c.field for c in retour.other_changes] == ["commentaire_client"]


def test_same_field_changed_twice_keeps_start_and_end(acme):
    from jarvis.sources.journal import Change, group_changes
    d, _ = acme
    t = datetime.now()
    first = Change(t - timedelta(hours=2), d, "retour", "Retour X", "", "u", "modifie", "statut", "À faire", "INTE - En cours")
    second = Change(t - timedelta(hours=1), d, "retour", "Retour X", "", "u", "modifie", "statut", "INTE - En cours", "Validé")
    item = group_changes([second, first])[0][1][0]
    assert [(c.before, c.after) for c in item.changes] == [("À faire", "Validé")]



def test_word_diff_like_git():
    from jarvis.sources.journal import word_diff
    before = "Le client voit des visites en double sur la fiche du salarié depuis la reprise de juin, il faut corriger le filtre du transform."
    after = before.replace("le filtre du transform.", "le filtre de date du transform et relancer le DAG.")
    diff = word_diff(before, after)
    assert ("+", "de date ") in diff and ("-", "transform.") in diff and ("+", "transform et relancer le DAG.") in diff
    assert diff[0] == ("=", "… de juin, il faut corriger le filtre ")  # contexte raccourci avant la modification
    assert word_diff("", "Nouvelle analyse.") == [("+", "Nouvelle analyse.")]
    assert word_diff("Texte retiré.", "") == [("-", "Texte retiré.")]


def test_ticket_of_a_retour_shows_details_content_and_history(app):
    html = app.get("/deploiements/acme/ticket/retour/0001ab", headers={"HX-Request": "true"}).text
    assert 'class="ticket"' in html and "<html" not in html  # fragment pour le panneau
    assert "Informations" in html and "Contenu du retour" in html and "Historique" in html
    assert "Non vérifié" in html and "Nouveau" in html  # changement de statut et texte ajouté, notés par la synchro
    assert "Lancer un agent" in html or "Aucun agent" in html
    page = app.get("/deploiements/acme/ticket/retour/0001AB").text
    assert "<html" in page and 'class="ticket"' in page  # page entière dans un nouvel onglet


def test_ticket_of_an_action_and_unknown_tickets(app, acme):
    d, _ = acme
    a = next(a for a in d.actions if a.ref)
    html = app.get(f"/deploiements/acme/ticket/action/{a.ref}", headers={"HX-Request": "true"}).text
    assert a.title in html and "<dt>Équipe" in html and "Ouvrir dans Notion" in html
    assert app.get("/deploiements/acme/ticket/retour/ZZZZZZ").status_code == 404
    assert app.get("/deploiements/acme/ticket/autre/0001AB").status_code == 404


def test_lists_open_tickets_in_the_drawer(app):
    for path in ["/deploiements/acme/recette?tous=true", "/deploiements/acme/actions?tous=true", "/deploiements/acme/recette?vue=kanban&tous=true"]:
        html = app.get(path).text
        assert 'data-ticket href="/deploiements/acme/ticket/' in html, path
        assert "data-ticket-card" in html, path  # toute la carte ou la ligne est cliquable


def test_home_counters_lead_to_the_counted_tickets(app, acme):
    html = app.get("/").text
    # un seul retour aujourd'hui : la tuile ouvre directement son ticket dans le panneau
    assert 'class="stat stat-todo stat-link" href="/deploiements/acme/ticket/retour/0001AB" data-ticket' in html
    # le seul retard n'a pas de ticket (pas de lien Notion) : la tuile ouvre la liste filtrée
    assert 'class="stat stat-ko stat-link" href="/deadlines?periode=retard"' in html
    assert 'class="count-link" href="/deadlines?periode=retard"' in html  # la phrase de Jarvis aussi
    assert 'href="/deadlines?periode=semaine"' not in html  # rien dans les 7 jours : rien à ouvrir
    d, _ = acme
    d.actions.append(Action(title="Relancer le client", status="À faire", due=date.today(), notion_url="https://app.notion.com/" + "d" * 32))
    assert 'class="stat stat-todo stat-link" href="/deadlines?periode=aujourdhui"' in app.get("/").text  # deux : la liste


def test_deadlines_filtered_by_period_link_each_ticket(app):
    late = app.get("/deadlines?periode=retard").text
    assert "Préparer le COPIL" in late and "Retour 0001AB" not in late and 'class="active" data-view="deadlines.periode:retard"' in late
    today = app.get("/deadlines?periode=aujourdhui").text
    assert 'data-ticket>Retour 0001AB' in today and "Préparer le COPIL" not in today
    assert "Déploiement" not in app.get("/deadlines?periode=semaine").text.split("<tbody>")[1]  # jalons exclus, comme à l'accueil
    assert "Préparer le COPIL" in app.get("/deadlines?periode=nimporte").text  # période inconnue : tout


def test_deadlines_calendar_and_client_choice(app, acme):
    d, _ = acme
    other = Deployment(slug="globex", client="Globex", software="Pulse",
                       actions=[Action(title="Livrer le mapping", status="À faire", due=date.today())])
    import jarvis.main as m
    m.fiches.list_deployments = lambda: [d, other]
    html = app.get("/deadlines?vue=calendrier").text
    month = date.today().strftime("%Y-%m")
    assert 'class="cal-grid"' in html and "Livrer le mapping" not in html  # client en cours
    late = date.today() - timedelta(days=2)  # « Préparer le COPIL » : dans le mois d'avant les 1er et 2 du mois
    assert "Préparer le COPIL" in app.get(f"/deadlines?vue=calendrier&mois={late:%Y-%m}").text
    assert 'data-ticket>Retour 0001AB' in html  # chaque échéance ouvre son ticket
    assert "vue=calendrier" in html and f"mois={month}" in html
    everyone = app.get("/deadlines?vue=calendrier&client=tous").text
    assert "Livrer le mapping" in everyone and 'class="muted cal-client">Globex' in everyone
    only_globex = app.get("/deadlines?client=globex").text
    assert "Livrer le mapping" in only_globex and "Préparer le COPIL" not in only_globex
    assert '<option value="globex" selected>' in only_globex
    nav = app.get(f"/deadlines?vue=calendrier&client=globex&mois={month}").text
    assert "client=globex" in nav.split('aria-label="Mois suivant"')[0].rsplit("<a", 1)[1]  # navigation : client gardé
    assert app.get("/deadlines?vue=calendrier&mois=nimporte").status_code == 200  # mois illisible : mois en cours


def test_a_traiter_shows_one_period_at_a_time_without_dropping_any():
    """« À traiter » : une période visible (la plus urgente), les autres dans la page derrière leur onglet, rien de retiré."""
    from jarvis.main import app
    html = TestClient(app).get("/").text
    panes = re.findall(r'<div class="todo-pane" id="todo-(\w+)"[^>]*?( hidden)?>', html)
    assert panes and panes[0][1] == "" and all(h == " hidden" for _, h in panes[1:])  # la première visible, les autres masquées
    for periode, _ in panes:
        assert f'data-todo-tab="{periode}"' in html and f'href="/deadlines?periode={periode}"' in html


def test_several_changed_texts_keep_the_markup_balanced(acme, app):
    d, folder = acme
    now = datetime.now().isoformat(timespec="seconds")
    (folder.parent / "notion" / "acme" / "journal.json").write_text(json.dumps([
        {"quand": now, "base": "recette", "url": R, "type": "modifie", "champ": field, "avant": None, "apres": "Un mot"} for field in ("commentaire_client", "analyse")]))
    html = app.get("/quoi-de-neuf").text
    assert html.count('class="wn-diff"') == 2 and html.count("<div") == html.count("</div>")


def test_the_home_badge_is_red_only_before_the_deployment(app, acme):
    d, _ = acme
    badge = lambda: re.search(r'<span class="badge ([^"]*)">J[-+]', app.get("/").text)[1]
    assert badge() == "g-ko"  # dans 10 jours
    d.milestones = {"deploiement": date.today() - timedelta(days=20)}
    assert badge() == ""


def test_actions_tab_shows_and_filters_the_owners_read_from_notion(app, acme):
    d, _ = acme
    d.actions.append(Action(title="Valider les statuts", status="En cours", owners=["Alex Martin", "Sam Petit"]))
    html = app.get("/deploiements/acme/actions").text
    assert '<th data-filter data-multi>Responsable</th>' in html and 'data-values="Alex Martin|Sam Petit">Alex Martin, Sam Petit</td>' in html
    assert 'data-values="Sans responsable"' in html
    board = app.get("/deploiements/acme/actions?vue=kanban").text
    assert 'data-responsable="Alex Martin|Sam Petit"' in board and 'data-responsable="Sans responsable"' in board
