"""Pages de l'équipe dans le cockpit : accueil tous clients, échéances par urgence, notifications sans filtre caché, confirmation
après une configuration, une seule place par tâche (données fictives de demo/)."""

import re
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Action, Deployment
from jarvis.rendu import compte
from jarvis.search import Index
from jarvis.sources import watchers

DEMO, EXEMPLE = "client-demo", "client-exemple"
NOW = datetime(2026, 11, 12, 14, 0)  # un jeudi


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(main.claude, "runs", [])  # les agents et enchaînements laissés par d'autres tests m'attendraient ici
    monkeypatch.setattr(main.dag_chains, "chains", [])
    for path in (main.personal.path, main.notifications.path):
        path.unlink(missing_ok=True)
    return TestClient(main.app, cookies={main.INTERFACE_COOKIE: "cockpit", main.CLIENT_COOKIE: DEMO})


def page(html: str) -> str:
    return html.split("<main>", 1)[1].split("</main>")[0].replace("&#39;", "'")


def groups(html: str) -> list[str]:
    return re.findall(r'<h2 class="ck-group-title">(?:<a[^>]*>)?([^<]+?)\s*<', html)


def quiet(**kw) -> Deployment:
    """Client dont Jarvis sait tout, sans rien à traiter."""
    return Deployment(slug="calme", client="Calme", software="Uegar", **{"synced_at": f"{datetime.now():%d/%m/%Y %H:%M}", "injection_counts": {"Terminé": 2},
                                                                       "milestones": {"deploiement": date.today() + timedelta(days=60)}, **kw})


@pytest.mark.parametrize(("n", "words", "expected"), [
    (0, ("retour ouvert",), "0 retour ouvert"), (1, ("retour ouvert",), "1 retour ouvert"), (3, ("retour ouvert",), "3 retours ouverts"),
    (2, ("injection KO",), "2 injections KO"), (2, ("point de vigilance", "points de vigilance"), "2 points de vigilance")])
def test_counts_are_written_with_the_right_plural(n, words, expected):
    assert compte(n, *words) == expected
    assert main.templates.env.from_string("{{ n | compte(*w) }}").render(n=n, w=words) == expected


# ------------------------------------------------------------ Accueil
def test_home_gathers_every_client_then_lists_them(app, demo_today):
    html = page(app.get("/accueil").text)
    assert "Cadrer le périmètre de reprise" in html and "Mapping des codes AMT" in html  # un retard de chaque client, quel que soit celui en cours
    assert groups(html)[0] == "En retard" and html.index("En retard") < html.index('class="pg-clients"')
    rows = html.split('class="pg-clients"', 1)[1].split("</table>")[0]
    assert [f'href="/deploiements/{slug}"' in rows for slug in (DEMO, EXEMPLE)] == [True, True] and "J-25" in rows and "J-67" in rows


def test_home_never_says_all_is_well_when_something_is_unknown(app, monkeypatch):
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [quiet()])
    assert "Rien à traiter cette semaine." in page(app.get("/accueil").text)
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [quiet(synced_at="")])
    html = page(app.get("/accueil").text)
    assert "Rien à traiter dans ce que Jarvis a lu. Il manque des informations sur 1 client." in html and "Jamais lu dans Notion" in html
    old = TestClient(main.app).get("/accueil").text  # même règle dans l'interface d'avant
    assert "dans ce que Jarvis a lu" in old and "Jamais lu dans Notion" in old and "au vert" not in old


def test_what_jarvis_does_not_know_about_a_client():
    fresh = {"synced_at": "12/11/2026 13:00"}
    assert watchers.unknowns(quiet(**fresh), NOW) == []
    assert watchers.unknowns(quiet(synced_at="12/11/2026 08:00"), NOW) == ["Notion lu le 12/11 à 08:00"]  # plus de 4 h, en journée
    assert watchers.unknowns(quiet(synced_at="12/11/2026 08:00"), NOW.replace(hour=22)) == []  # le soir, rien d'anormal
    assert watchers.unknowns(quiet(**fresh, milestones={}, injection_counts={}), NOW) == ["Pas de date de déploiement", "Aucune injection lue"]


# ------------------------------------------------------------ Échéances
def test_deadlines_are_grouped_by_urgency_and_a_late_one_stands_out(app, monkeypatch):
    today = date.today()
    d = quiet(milestones={"kickoff": today - timedelta(days=30), "deploiement": today + timedelta(days=60)},
              actions=[Action(title=t, status="À faire", due=today + timedelta(days=n)) for t, n in (("Vieux", -2), ("Du jour", 0), ("Bientôt", 7))])
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    html = page(app.get("/deadlines").text)
    assert "<h1>Échéances</h1>" in html and groups(html) == ["En retard", "Aujourd'hui", "7 jours", "Plus tard"]
    late = html.split("Vieux")[0].rsplit("<li", 1)[1]
    assert "is-ko" in late and "2 jours de retard" in html
    assert "Jalons passés" in html and "Kick-off" in html.split("Jalons passés")[1]  # un jalon passé est fait, pas en retard
    row = TestClient(main.app).get("/deadlines").text.split("Vieux")[0].rsplit("<tr", 1)[1]
    assert "past" not in row and "g-ko" in row  # l'interface d'avant ne le grise plus


# ------------------------------------------------------------ Notifications, configuration
def test_notifications_are_not_filtered_on_the_current_client(app):
    main.notifications.add("a", "sync", "info", "Autre client", client="Client Exemple")
    main.notifications.add("b", "sync", "info", "Client en cours", client="Client Démo")
    html = page(app.get("/notifications").text)
    assert html.count('class="notif ') == 2 and "2 non lues" in html and "Aujourd'hui" in html
    assert "Client:pour" in html and "data-client=" not in html  # filters.js présélectionne tout filtre nommé « client »


def test_the_confirmation_names_the_client_only_on_its_own_screen(app):
    assert "Client Démo : configuration enregistrée." in app.get(f"/deploiements/{DEMO}?enregistre=1").text
    assert "configuration enregistrée" not in app.get(f"/deploiements/{DEMO}").text
    assert "configuration enregistrée" not in app.get("/clients?enregistre=1").text


# ------------------------------------------------------------ Recherche
@pytest.mark.parametrize(("query", "url"), [
    ("réglages", "/reglages"), ("paramètres", "/reglages"), ("thème", "/reglages#affichage"), ("dark mode", "/reglages#affichage"), ("deadlines", "/deadlines"), ("échéances", "/deadlines"),
    ("notifications", "/notifications"), ("alertes", "/notifications"), ("archives", "/agents/archives"), ("clients archivés", "/clients#archives"),
    ("tous les dags", f"/deploiements/{DEMO}/dags"), ("état des lieux", f"/deploiements/{DEMO}/rapport/etat-des-lieux"), ("stacks", "https://snap.example/")])
def test_the_palette_finds_every_page_by_its_usual_names(query, url):
    index = Index(main.fiches.list_deployments(), (), date.today(), main.PAGES + main.CROSS_PAGES, main.DEPLOYMENT_TABS, main.ticket_url,
                  lambda d: [("snap", "https://snap.example/")])
    assert url in [h.item.url for _, _, hits in index.search(query).groups for h in hits]


def test_the_palette_presses_the_buttons_of_the_page(app):
    found = {q: app.get("/palette", params={"q": q}).text for q in ("flow digger", "ma todo", "console", "thème")}
    assert [f'data-pal-action="{a}"' in html for a, html in zip(("flow-digger", "todo", "console", "theme"), found.values())] == [True] * 4


# ------------------------------------------------------------ Ma todo et notes
def test_a_task_shows_once_per_panel_and_all_clients_means_all(app):
    main.personal.add_todo(EXEMPLE, "Tâche de l'autre client")
    main.personal.add_todo("", "Tâche générale")
    everyone = app.get("/ma-todo").text
    assert everyone.count("Tâche de l") == everyone.count("Tâche générale") == 2  # le libellé et le nom du bouton qui la supprime
    assert "Tâche de l" not in app.get(f"/ma-todo?client={DEMO}").text
    assert "todo-box" not in app.get("/perso/notes").text and "<textarea" in app.get("/perso/notes").text  # les notes, sans les tâches


# ------------------------------------------------------------ Réglages
def test_display_settings_are_in_one_place(app):
    part = page(app.get("/reglages").text).split('id="affichage"', 1)[1].split("</section>")[0]
    assert re.findall(r"<h3>([^<]+)</h3>", part) == ["Thème", "Vue", "Interface", "Animations"]
    assert re.findall(r'value="(\w+)" class="secondary" aria-pressed="true"', part) == ["jarvis", "cockpit", "on"]
