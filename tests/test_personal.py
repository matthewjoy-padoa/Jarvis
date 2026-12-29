"""Perso : brief du matin, tickets épinglés, notes par client, rappels (données fictives de demo/)."""

import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from jarvis import brief, main
from jarvis.models import Action, Deployment, RetourRecette
from jarvis.sources.personal import NOTE_MAX, PersonalStore, remind_date

SLUG, REF = "client-demo", "R-01"
TICKET = f"/deploiements/{SLUG}/ticket/retour/{REF}"


@pytest.fixture(autouse=True)
def clean():
    """Chaque test part sans épingle, note, rappel ni notification."""
    for path in (main.personal.path, main.notifications.path):
        path.unlink(missing_ok=True)
    yield


@pytest.fixture
def client():
    c = TestClient(main.app)
    c.cookies.set(main.CLIENT_COOKIE, SLUG)
    return c


# ------------------------------------------------------------ Stockage
def test_store_keeps_pins_notes_and_reminders_across_instances(tmp_path):
    store = PersonalStore(tmp_path / "perso.json")
    assert store.toggle_pin("acme", "retour", "0001AB") is True
    store.set_note("acme", "  Contact : la DSI  ")
    r = store.add_reminder(date(2026, 11, 16), "Relancer la DSI", "acme")
    again = PersonalStore(tmp_path / "perso.json")
    assert again.is_pinned("acme", "retour", "0001AB") and again.note("acme") == "Contact : la DSI"
    assert [(x.id, x.due, x.label) for x in again.reminders("acme")] == [(r.id, date(2026, 11, 16), "Relancer la DSI")]
    assert again.toggle_pin("acme", "retour", "0001AB") is False and again.pins() == []
    again.set_note("acme", "")
    again.remove_reminder(r.id)
    assert again.note("acme") == "" and again.reminders() == []


def test_reminders_of_a_client_include_the_free_ones_only(tmp_path):
    store = PersonalStore(tmp_path / "perso.json")
    store.add_reminder(date(2026, 11, 20), "Autre client", "autre")
    store.add_reminder(date(2026, 11, 18), "Libre")
    store.add_reminder(date(2026, 11, 17), "Acme", "acme")
    assert [r.label for r in store.reminders("acme")] == ["Acme", "Libre"]
    assert len(store.reminders()) == 3


@pytest.mark.parametrize(("when", "day", "expected"), [
    ("demain", "", date(2026, 11, 14)),
    ("lundi", "", date(2026, 11, 16)),      # vendredi 13 → lundi 16
    ("semaine", "", date(2026, 11, 20)),
    ("date", "2026-12-01", date(2026, 12, 1)),
    ("date", "2026-11-12", None),            # passée
    ("date", "pas une date", None),
    ("", "", None),
])
def test_remind_date(when, day, expected):
    assert remind_date(when, day, date(2026, 11, 13)) == expected


def test_monday_reminder_on_a_monday_is_next_week():
    assert remind_date("lundi", "", date(2026, 11, 16)) == date(2026, 11, 23)


# ------------------------------------------------------------ Brief
def test_brief_lists_late_today_week_ko_milestones_and_reminders(tmp_path):
    today = date(2026, 11, 13)
    d = Deployment(
        slug="acme", client="Acme", software="Uegar",
        milestones={"deploiement": today + timedelta(days=5), "freeze": today + timedelta(days=30)},
        actions=[Action(title="Injection des firms", injection=True, status="En cours", injection_status="Vérification KO recette", resources=["firm"]),
                 Action(title="Préparer le COPIL", status="À faire", due=today - timedelta(days=2)),
                 Action(title="Envoyer le planning", status="À faire", due=today + timedelta(days=3))],
        retours=[RetourRecette(id="0001AB", data_type="Adhérents", status="À faire", due=today)],
    )
    store = PersonalStore(tmp_path / "perso.json")
    reminders = [store.add_reminder(today, "Relancer la DSI", "acme"), store.add_reminder(today, "Poser mes congés")]
    text = brief.build([d], main._deadlines([d]), reminders, today, main._in_period)
    assert text.splitlines()[0] == "*Brief du vendredi 13 novembre*"
    for expected in ("*Acme* · déploiement le 18/11/2026 (J-5)", "🔴 En retard (1)", "• 11/11 · Action · Préparer le COPIL", "🟠 Aujourd'hui (1)",
                     "🟡 Dans les 7 jours (1)", "• 16/11 · Action · Envoyer le planning",
                     "🏁 Jalons dans les 7 jours (1)", "• Relancer la DSI", "• Poser mes congés"):
        assert expected in text, expected
    assert "13/12" not in text  # jalon à 30 jours : hors brief
    assert "Injections KO" not in text  # la colonne d'injection ne décide plus de l'état d'une carte : pas de KO d'injection


def test_brief_of_a_quiet_client_says_so_and_long_sections_are_cut():
    today = date(2026, 11, 13)
    quiet = Deployment(slug="calme", client="Calme", software="Uegar")
    busy = Deployment(slug="acme", client="Acme", software="Uegar",
                      actions=[Action(title=f"Action {n}", status="À faire", due=today - timedelta(days=1)) for n in range(11)])
    text = brief.build([quiet, busy], main._deadlines([quiet, busy]), [], today, main._in_period)
    assert "Rien en retard ni à échéance cette semaine." in text
    assert "🔴 En retard (11)" in text and "• … et 3 autre(s)" in text and "Action 8" not in text


def test_home_has_the_brief_button_and_the_page_can_show_every_client(client):
    assert 'href="/brief"' in client.get("/").text
    one = client.get("/brief").text
    assert 'id="brief-copy"' in one and "*Client Démo*" in one and "*Client Exemple*" not in one
    assert "*Client Exemple*" in client.get("/brief?tous=true").text


# ------------------------------------------------------------ Épingles et notes
def test_pinning_a_ticket_puts_it_on_the_home_page(client):
    assert "Épingler" in client.get(TICKET).text and "Épinglés" not in client.get("/").text
    r = client.post(f"/perso/epingle/{SLUG}/retour/{REF.lower()}")
    assert r.status_code == 200 and "Épinglé" in r.text and 'aria-pressed="true"' in r.text
    home = client.get("/").text
    assert "Épinglés" in home and f'href="{TICKET}"' in home
    assert 'aria-pressed="false"' in client.post(f"/perso/epingle/{SLUG}/retour/{REF}").text
    assert "Épinglés" not in client.get("/").text


def test_a_pinned_ticket_also_shows_on_the_synthese_of_its_client_only(client):
    synthese = f"/deploiements/{SLUG}/synthese"
    assert "Épinglés" not in client.get(synthese).text
    client.post(f"/perso/epingle/{SLUG}/retour/{REF}")
    page = client.get(synthese).text
    assert "Épinglés" in page and f'href="{TICKET}"' in page
    assert "Épinglés" not in client.get("/deploiements/client-exemple/synthese").text


def test_pins_stay_with_their_client(client):
    client.post(f"/perso/epingle/{SLUG}/retour/{REF}")
    client.cookies.set(main.CLIENT_COOKIE, "client-exemple")
    assert "Épinglés" not in client.get("/").text


@pytest.mark.parametrize("url", [f"/perso/epingle/{SLUG}/retour/INCONNU", f"/perso/epingle/{SLUG}/autre/{REF}", f"/perso/epingle/inconnu/retour/{REF}"])
def test_only_known_tickets_can_be_pinned(client, url):
    assert client.post(url).status_code == 404 and main.personal.pins() == []


def test_a_client_note_is_saved_and_shown_on_its_synthese_only(client):
    r = client.post(f"/perso/note/{SLUG}", data={"texte": "Contact : la DSI <le lundi>"})
    assert r.status_code == 204  # l'état « Enregistré » est écrit par la page (notes.js)
    assert "Contact : la DSI &lt;le lundi&gt;" in client.get(f"/deploiements/{SLUG}/synthese").text
    assert "Contact : la DSI" not in client.get("/deploiements/client-exemple/synthese").text
    assert client.post("/perso/note/inconnu", data={"texte": "x"}).status_code == 404


# ------------------------------------------------------------ Rappels
def test_every_page_has_the_notes_button_and_its_panel_is_loaded_on_demand(client):
    page = client.get("/").text
    assert "data-notes-open" in page and 'hx-get="/perso/notes"' in page and "/static/notes.js" in page
    assert "<textarea" not in page.split('id="notes"')[1].split("</section>")[0]


def test_the_notes_panel_holds_the_current_client_note_and_a_general_one(client):
    client.post(f"/perso/note/{SLUG}", data={"texte": "Note du client"})
    assert client.post("/perso/note", data={"texte": "Penser au <daily>"}).status_code == 204
    client.cookies.set("jarvis_client", SLUG)
    panel = client.get("/perso/notes").text
    assert f'hx-post="/perso/note/{SLUG}"' in panel and "Note du client" in panel
    assert 'hx-post="/perso/note"' in panel and "Penser au &lt;daily&gt;" in panel
    client.cookies.set("jarvis_client", "client-exemple")
    other = client.get("/perso/notes").text
    assert "Note du client" not in other and "Penser au &lt;daily&gt;" in other
    assert "Penser au" not in client.get(f"/deploiements/{SLUG}/synthese").text


def test_a_ticket_reminder_takes_the_ticket_label_and_shows_on_the_ticket_and_home(client):
    r = client.post("/perso/rappel", data={"slug": SLUG, "kind": "retour", "ref": REF, "quand": "lundi", "label": "ignoré"})
    assert r.status_code == 200 and "Rappel le" in r.text
    [reminder] = main.personal.reminders()
    assert (reminder.slug, reminder.kind, reminder.ref) == (SLUG, "retour", REF) and reminder.label != "ignoré"
    assert reminder.due > date.today() and reminder.due.weekday() == 0
    assert "Rappel le" in client.get(TICKET).text and f'href="{TICKET}"' in client.get("/").text.split('id="reminders"')[1]


def test_a_free_reminder_needs_a_label_and_a_coming_date(client):
    assert "Écris ce qu" in client.post("/perso/rappel", data={"slug": SLUG, "quand": "demain", "label": " "}).text
    assert "Choisis une date à venir" in client.post("/perso/rappel", data={"slug": SLUG, "quand": "date", "jour": "2020-01-01", "label": "x"}).text
    assert main.personal.reminders() == []
    ok = client.post("/perso/rappel", data={"slug": SLUG, "quand": "demain", "label": "Relancer la DSI"})
    assert 'id="reminders"' in ok.text and "Relancer la DSI" in ok.text


def test_a_due_reminder_becomes_one_notification_until_done(client):
    due = main.personal.add_reminder(date.today(), "Relancer la DSI", SLUG, "retour", REF)
    main.personal.add_reminder(date.today() + timedelta(days=1), "Pas encore")
    for _ in range(2):  # deux passages de la veille : une seule notification
        client.get("/notifications/compte")
    notes = [n for n in main.notifications.all() if n.kind == "rappel"]
    assert [(n.title, n.link, n.client, n.icon) for n in notes] == [("Rappel : Relancer la DSI", TICKET, "Client Démo", "bell")]
    assert client.post(f"/perso/rappel/{due.id}/fait").text == ""
    assert [r.label for r in main.personal.reminders()] == ["Pas encore"]


# ------------------------------------------------------------ To-do list des notes
def test_store_keeps_a_todo_list_per_client(tmp_path):
    store = PersonalStore(tmp_path / "perso.json")
    store.add_todo("acme", "  Relancer   la DSI ")
    store.add_todo("acme", "Valider le mapping")
    store.add_todo("", "Préparer le point d'équipe")
    store.add_todo("acme", "   ")  # vide : ignorée
    again = PersonalStore(tmp_path / "perso.json")  # relu depuis le fichier
    assert [(t["label"], t["done"]) for t in again.todos("acme")] == [("Relancer la DSI", False), ("Valider le mapping", False)]
    assert [t["label"] for t in again.todos("")] == ["Préparer le point d'équipe"]
    assert again.todos("autre") == [] and again.todos_left("acme") == 2


def test_a_done_task_goes_last_and_can_be_unchecked_or_removed(tmp_path):
    store = PersonalStore(tmp_path / "perso.json")
    store.add_todo("acme", "Relancer la DSI")
    store.add_todo("acme", "Valider le mapping")
    first, second = store.todos("acme")
    assert store.toggle_todo(first["id"]) == "acme"
    assert [(t["label"], t["done"]) for t in store.todos("acme")] == [("Valider le mapping", False), ("Relancer la DSI", True)]
    assert store.todos_left("acme") == 1
    store.toggle_todo(first["id"])
    assert store.todos_left("acme") == 2  # décochée
    assert store.remove_todo(second["id"]) == "acme"
    assert [t["label"] for t in store.todos("acme")] == ["Relancer la DSI"]
    assert store.toggle_todo(999) is None and store.remove_todo(999) is None  # tâche inconnue


def test_a_removed_task_number_is_never_given_again(tmp_path):
    store = PersonalStore(tmp_path / "perso.json")
    store.add_todo("acme", "A")
    store.add_todo("acme", "B")
    store.remove_todo(store.todos("acme")[1]["id"])
    store.add_todo("acme", "C")
    assert [t["id"] for t in store.todos("acme")] == [1, 3]


def test_the_todo_list_is_in_the_client_notes_and_the_general_ones(client):
    client.cookies.set("jarvis_client", SLUG)
    added = client.post("/perso/todo", data={"slug": SLUG, "label": "Relancer la <DSI>"}).text
    assert f'class="todo-box" data-todo-slug="{SLUG}"' in added and "Relancer la &lt;DSI&gt;" in added and "· 1 sur 1" in added
    assert " autofocus" in added and " autofocus" not in client.get(f"/deploiements/{SLUG}/synthese").text  # curseur gardé après un ajout seulement
    general = client.post("/perso/todo", data={"slug": "", "label": "Point d'équipe"}).text
    assert "Point d&#39;équipe" in general and "Relancer la" not in general  # la générale, à part
    todo_id = main.personal.todos(SLUG)[0]["id"]
    done = client.post(f"/perso/todo/{todo_id}/cocher").text
    assert " checked" in done and "· 0 sur 1" in done
    panel = client.get("/perso/notes").text
    assert panel.count('class="todo-box"') == 2 and 'data-todo-slug=""' in panel and "Relancer la &lt;DSI&gt;" in panel and "Point d&#39;équipe" in panel
    fiche = client.get(f"/deploiements/{SLUG}/synthese").text
    assert "Relancer la &lt;DSI&gt;" in fiche and f'name="slug" value="{SLUG}"' in fiche
    assert "Relancer la" not in client.get("/deploiements/client-exemple/synthese").text  # celle d'un autre client
    client.post(f"/perso/todo/{todo_id}/cocher")
    assert "· 1 à faire" in client.get(f"/deploiements/{SLUG}/synthese").text  # compteur dans le titre replié de « Mes notes »
    assert "Relancer la" not in client.post(f"/perso/todo/{todo_id}/supprimer").text
    assert client.post(f"/perso/todo/{todo_id}/cocher").status_code == 404
    assert client.post("/perso/todo", data={"slug": "inconnu", "label": "x"}).status_code == 404


def test_unknown_keys_of_the_personal_file_are_kept(tmp_path):
    path = tmp_path / "perso.json"
    path.write_text('{"plus_tard": {"x": 1}}', encoding="utf-8")  # donnée d'une version plus récente de Jarvis
    PersonalStore(path).set_note("acme", "Une note")
    assert '"plus_tard"' in path.read_text(encoding="utf-8")


def test_every_page_says_when_an_action_did_not_go_through(client):
    """errors.js : une action htmx qui écrit et échoue (Jarvis injoignable, erreur) le dit ; la to-do list l'accueille."""
    for page in ("/", f"/deploiements/{SLUG}/synthese", "/reglages"):
        assert '<script src="/static/errors.js?v=' in client.get(page).text
    page = client.get(f"/deploiements/{SLUG}/synthese").text  # panneau Notes (base.html) et bloc « Mes notes » de la fiche
    assert page.count("data-save-scope") == 2 and page.count("data-save-status") == 2  # un état commun par zone
    panel = client.get("/perso/notes").text
    assert "note-out" not in panel and 'hx-swap="none"' in panel  # plus d'état sous chaque note
    script = client.get("/static/errors.js").text
    assert "htmx:afterRequest" in script and "Non pris en compte" in script


def test_a_ticket_keeps_one_text_button_and_icons_for_the_rest(client):
    """Fiche d'un ticket : l'épingle, le rappel et « ouvrir en grand » sont des icônes nommées (info-bulle, aria-label) ;
    les choix du rappel sont dans le menu de la cloche, qui montre la date du rappel posé."""
    page = client.get(TICKET).text
    assert "Nouvel onglet ↗" not in page and 'data-tip="Ouvrir en grand"' in page and 'data-tip="Épingler"' in page
    assert '<details class="remind remind-menu">' in page and 'data-tip="Me le rappeler"' in page and "remind-next" not in page
    slug, kind, ref = TICKET.strip("/").split("/")[1], TICKET.split("/")[-2], TICKET.split("/")[-1]
    reminded = client.post("/perso/rappel", data={"quand": "demain", "slug": slug, "kind": kind, "ref": ref}).text
    assert '<details class="remind remind-menu">' in reminded and 'class="remind-next"' in reminded and "Rappel le" in reminded  # menu refermé
    posted = main.personal.reminders_for(slug, kind, ref)[0]
    dropped = client.post(f"/perso/rappel/{posted.id}/fait?fiche=1").text  # retiré depuis le menu : la cloche perd sa date
    assert '<details class="remind remind-menu">' in dropped and "remind-next" not in dropped and "Rappel le" not in dropped
    late = client.post("/perso/rappel", data={"quand": "date", "jour": "2020-01-01", "slug": slug, "kind": kind, "ref": ref}).text
    assert '<details class="remind remind-menu" open>' in late and "Choisis une date à venir." in late  # l'erreur garde le menu ouvert


# ------------------------------------------------------------ Une même note écrite dans deux pages
def seen_in(page: str, path: str) -> str:
    """Empreinte de la note telle que la page l'a affichée, renvoyée par notes.js à chaque enregistrement."""
    return re.search(rf'hx-post="{path}"[^>]*data-empreinte="(\w+)"', page).group(1)


def test_a_page_left_open_does_not_erase_what_another_one_wrote(client):
    path = f"/perso/note/{SLUG}"
    client.post(path, data={"texte": "Contact : la DSI"})
    old = seen_in(client.get(f"/deploiements/{SLUG}/synthese").text, path)  # onglet ouvert le matin
    elsewhere = client.post(path, data={"texte": "Contact : la DSI\nBascule le 12", "empreinte": old})
    assert elsewhere.status_code == 204 and elsewhere.headers["x-note-empreinte"] != old  # enregistrement normal : rien à montrer

    late = client.post(path, data={"texte": "Contact : le DAF <b>", "empreinte": old})
    before = late.json()["avant"]  # ce que la page met devant son texte, sans toucher à ce qui y est tapé
    assert before.startswith("Contact : la DSI\nBascule le 12\n") and "autre page" in before
    assert main.personal.note(SLUG) == before + "Contact : le DAF <b>"
    # La page suit avec la nouvelle empreinte : la suite de la frappe s'enregistre comme d'habitude, sans doublon.
    after = client.post(path, data={"texte": before + "Contact : le DAF <b>, le lundi", "empreinte": late.headers["x-note-empreinte"]})
    assert after.status_code == 204 and main.personal.note(SLUG) == before + "Contact : le DAF <b>, le lundi"


def test_a_note_emptied_in_an_old_page_keeps_what_was_written_elsewhere(client):
    client.post("/perso/note", data={"texte": "Un"})
    old = seen_in(client.get("/perso/notes").text, "/perso/note")
    client.post("/perso/note", data={"texte": "Un deux", "empreinte": old})
    assert client.post("/perso/note", data={"texte": "", "empreinte": old}).json()["avant"] == "Un deux"
    assert main.personal.note("") == "Un deux"
    kept = client.post("/perso/note", data={"texte": "Un deux trois", "empreinte": old})  # contient déjà tout : rien à réunir
    assert kept.status_code == 204 and main.personal.note("") == "Un deux trois"


def test_a_page_opened_before_the_update_still_saves_its_note(client):
    client.post("/perso/note", data={"texte": "Un"})
    assert client.post("/perso/note", data={"texte": "Deux"}).status_code == 204  # sans empreinte
    assert main.personal.note("") == "Deux"


def test_a_note_too_long_is_refused_instead_of_being_cut(client):
    client.post("/perso/note", data={"texte": "Un"})
    assert client.post("/perso/note", data={"texte": "x" * (NOTE_MAX + 1)}).status_code == 413
    assert main.personal.note("") == "Un"


def test_a_page_coming_back_to_the_front_can_read_its_notes_again(client):
    client.post(f"/perso/note/{SLUG}", data={"texte": "À jour"})
    read = client.get(f"/perso/note/{SLUG}")
    assert read.json() == {"texte": "À jour"} and read.headers["x-note-empreinte"] == seen_in(client.get("/perso/notes").text, f"/perso/note/{SLUG}")
    assert client.get("/perso/note").json() == {"texte": ""} and client.get("/perso/note/inconnu").status_code == 404


# ------------------------------------------------------------ Rappels : numéros, fichier illisible
def test_the_number_of_a_done_reminder_is_never_given_again(client):
    """Sinon le nouveau rappel passait pour déjà notifié, et « Fait » dans une page restée ouverte le supprimait."""
    add = lambda label: client.post("/perso/rappel", data={"quand": "date", "jour": date.today().isoformat(), "label": label})
    add("Premier")
    main._deadline_notes()
    first = main.personal.reminders()[0].id
    client.post(f"/perso/rappel/{first}/fait")
    add("Second")
    main._deadline_notes()
    assert [n.title for n in main.notifications.all() if n.kind == "rappel"] == ["Rappel : Second", "Rappel : Premier"]
    client.post(f"/perso/rappel/{first}/fait")  # page restée ouverte sur l'ancienne liste
    assert [r.label for r in main.personal.reminders()] == ["Second"]


def test_a_new_reminder_does_not_take_a_number_used_before_the_counter_existed(tmp_path):
    path = tmp_path / "perso.json"
    path.write_text('{"reminders": [{"id": 3, "due": "2026-11-20", "label": "Ancien", "slug": "", "kind": "", "ref": ""}]}', encoding="utf-8")
    store = PersonalStore(path)
    store.remove_reminder(3)
    assert store.add_reminder(date(2026, 11, 20), "Nouveau").id > 3


@pytest.mark.parametrize("content", [b'{"notes": {"x"', b"[1]", b"\xff\xfe"])
def test_an_unreadable_personal_file_is_set_aside_and_said(client, content):
    main.personal.path.write_bytes(content)
    try:
        assert client.get("/").status_code == 200 and client.get(f"/deploiements/{SLUG}/synthese").status_code == 200
        [aside] = main.personal.path.parent.glob("perso.illisible-*")
        assert aside.read_bytes() == content  # jamais réécrit : il se répare à la main
        main._deadline_notes()
        main._deadline_notes()
        [note] = [n for n in main.notifications.all() if aside.name in n.detail]
        assert note.level == "urgent"
        client.post("/perso/note", data={"texte": "On repart"})
        assert main.personal.note("") == "On repart" and aside.read_bytes() == content
    finally:
        for left in main.personal.path.parent.glob("perso.illisible-*"):
            left.unlink()


def test_an_unreadable_history_is_kept_and_said(client):
    """Enchaînements, réparations, PR des branches : le fichier abîmé était écrasé au premier enregistrement, sans un mot."""
    from jarvis.repairs import Repairs
    from jarvis.sources.dag_chain import ChainRunner
    files = (main.dag_chains.state_file, main.repair_log.state_file, main.branch_prs.state_file)
    before = {file: file.read_bytes() if file.exists() else None for file in files}
    try:
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"[{")
        assert ChainRunner(files[0], None).chains == [] and Repairs(files[1]).items == [] and main.branch_prs.get("b") == {}
        kept = [next(file.parent.glob(f"{file.stem}.illisible-*")) for file in files]
        assert all(p.read_bytes() == b"[{" for p in kept)
        main._deadline_notes()
        assert [sum(p.name in n.detail for n in main.notifications.all()) for p in kept] == [1, 1, 1]
    finally:
        for file, content in before.items():
            [left.unlink() for left in file.parent.glob(f"{file.stem}.illisible-*")]
            file.unlink(missing_ok=True) if content is None else file.write_bytes(content)
