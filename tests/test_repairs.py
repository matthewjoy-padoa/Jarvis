"""Rapport des réparations (repairs.py) : cause, changement, relance, et ce qu'il reste à faire."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis import dag_repair, main, repairs
from jarvis.repairs import Repair, Repairs
from jarvis.sources import ALREADY_RUNNING, ActionResult
from jarvis.sources.claude_runner import AgentRun
from jarvis.sources.dag_chain import ChainRunner, DagChain, Step
from jarvis.sources.dag_watch import DagWatch
from test_cockpit import FICHE, in_cockpit

NOW = datetime.now()
FIX = "src/mappings/demo/mappings.py"


def watch(i: int, status: str, minutes: int, dag: str = "demo_etl_firm") -> DagWatch:
    return DagWatch(id=i, slug="client-demo", client="Client Démo", customer="demo", dag_id=dag, run_id=f"r{i}", padoa_env="snap", card="",
                    started_at=NOW + timedelta(minutes=minutes), status=status, summary="" if status == "vert" else "Tâche load en échec.")


def repair(agent: int = 61, **more) -> Repair:
    return Repair(**{"agent": agent, "slug": "client-demo", "dag_id": "demo_etl_firm", "padoa_env": "snap", "started_at": NOW, "issue": "Tâche load en échec.",
                     "kind": dag_repair.FIXED, "note": "clé absente", "files": [FIX], "ended_at": NOW + timedelta(minutes=5)} | more)


@pytest.fixture
def app(demo_today, monkeypatch, tmp_path):
    """L'agent #61 a proposé une correction de code partagé ; le clone et les lancements sont faux."""
    clone = SimpleNamespace(branch="demo-jalon-3", files=[], loose=[], launched=[], sent=[])
    agent = AgentRun(id=61, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=NOW, ended_at=NOW, status="terminé",
                     about="client-demo", category=dag_repair.CATEGORY, summary="Le filtre manque.\nRÉPARATION : à valider — filtrer dans le code partagé")
    monkeypatch.setattr(main, "repair_log", Repairs(tmp_path / "reparations.json"))
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "chaines.json", None))
    monkeypatch.setattr(main, "_repair_followups", {})
    monkeypatch.setattr(main.claude, "runs", [agent])
    monkeypatch.setattr(main.dag_watch, "watches", [])
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "")
    monkeypatch.setattr(main.dag_repair, "branch", lambda repo: clone.branch)
    monkeypatch.setattr(main.dag_repair, "head", lambda repo: "abc")
    monkeypatch.setattr(main.dag_repair, "dirty_state", lambda repo: {})
    monkeypatch.setattr(main.dag_repair, "committed_files", lambda repo, since: clone.files)
    monkeypatch.setattr(main.dag_repair, "uncommitted_changes", lambda repo, before: clone.loose)
    monkeypatch.setattr(main, "_launch_watched", lambda dag, env, d, card: clone.launched.append((dag, env, card)) or (ActionResult(True, "lancé", simulated=False), None))
    monkeypatch.setattr(main.branch_prs, "update_later", lambda *args: clone.sent.append(args[:2]))
    main.repair_log.add(repair(kind=dag_repair.TO_VALIDATE, note="filtrer dans le code partagé", files=[], ended_at=NOW))
    clone.agent = agent
    return clone


def test_the_check_is_the_last_run_after_the_repair(tmp_path):
    log = Repairs(tmp_path / "r.json")
    wrong = lambda w: "" if w.status == "vert" else w.summary
    log.add(repair())
    row = lambda *watches: log.rows("client-demo", watches, wrong)[0]
    assert row(watch(1, "en échec ou incomplet", -10)).label == "Corrigé, pas encore relancé"  # un run d'avant ne prouve rien
    assert row(watch(2, "suivi en cours", 6)).label == "Relancé, en cours"
    assert row(watch(2, "vert", 6)).label == "Relancé, correction vérifiée" and row(watch(2, "vert", 6)).todo == ""
    failed = row(watch(2, "en échec ou incomplet", 6))
    assert (failed.label, failed.still) == ("Relancé, toujours en erreur", "Tâche load en échec.") and "ne suffit pas" in failed.todo
    # seconde tentative : le run entre les deux juge la première, le suivant juge la seconde
    log.add(repair(62, started_at=NOW + timedelta(minutes=20), ended_at=NOW + timedelta(minutes=25)))
    second, first = log.rows("client-demo", [watch(2, "en échec ou incomplet", 6), watch(3, "vert", 26)], wrong)
    assert (second.label, first.label) == ("Relancé, correction vérifiée", "Relancé, toujours en erreur")
    assert repairs.by_dag([second, first]) == [(second, [first])] and repairs.summary([second, first]) == ("done", "Relancé, correction vérifiée : 1")
    assert [r.repair.agent for r in log.rows("client-demo", [], wrong, days=7)] == [62]
    assert [r.agent for r in Repairs(tmp_path / "r.json").items] == [62, 61] and log.rows("autre", [], wrong) == []


def test_a_cause_outside_the_code_is_a_conclusion_of_its_own(app):
    d = replace(main.fiches.get_deployment("client-demo"), orchestrator=["demo"])
    text = dag_repair.brief(d, "demo_etl_firm", "snap", "b", 1, None, None, 1)
    assert "RÉPARATION : hors code — " in text and "la cause n'est pas dans le code" in text
    assert dag_repair.outcome("…\nRÉPARATION : hors code — table absente de la base source") == ("hors code", "table absente de la base source")
    step = Step("demo_etl_firm", "en réparation", repairs=1, repair_run=61, repair_base="abc", message="Tâche load en échec.")
    main.dag_chains.chains.append(DagChain(1, "client-demo", "Client Démo", "snap", [step], NOW, repair=True))
    main._repair_starts[61] = ("demo-jalon-3", {})
    app.agent.summary = "La table manque.\nRÉPARATION : hors code — table absente de la base source, à demander au client"
    main._agent_ended(app.agent)
    main._repair_starts.pop(61, None)
    assert not app.launched and main.repair_log.get(61).kind == "hors code"
    c = in_cockpit()
    card = c.get(f"{FICHE}/carte/reparations/toutes").text
    assert "Pas un problème de code" in card and "<strong>Pas dans le code</strong> : table absente de la base source" in card and "Rien, aucun fichier commité" in card
    assert "Lancer le DAG" in card and "La table manque." in card
    live = c.get(f"{FICHE}/en-cours").text
    asked = c.get(f"{FICHE}/a-faire/actions").text  # l'enchaînement arrêté est dans « On t'attend », et dit pourquoi
    assert 'title="Pas un problème de code : 1">Réparations</a>' in live and "firm sur snap" in asked and "pas un problème de code" in asked and f"{FICHE}/carte/reparations/toutes" in live
    assert any("Pas un problème de code · demo_etl_firm" == n.title for n in main.notifications.all())


def test_a_fix_asked_in_the_discussion_is_sent_and_the_dag_relaunched(app):
    app.files = ["src/extract/partage.sql"]
    main._agent_resumed(app.agent)
    app.agent.summary = "Fait.\nRÉPARATION : corrigé — filtre ajouté"
    main._agent_ended(app.agent)
    main._agent_ended(app.agent)  # la même fin vue deux fois : rien de plus
    assert app.launched == [("demo_etl_firm", "snap", "Vérification de la réparation #61")] and app.sent == [("demo-jalon-3", "client-demo")]
    done = main.repair_log.get(61)
    assert (done.kind, done.files, done.trouble) == ("corrigé", ["src/extract/partage.sql"], "")
    later = watch(9, "vert", 10)
    main.dag_watch.watches.append(later)
    main._watch_ended(later)
    assert any("Relancé, correction vérifiée · demo_etl_firm" == n.title for n in main.notifications.all())
    assert "Plus d&#39;erreur" in in_cockpit().get(f"{FICHE}/carte/reparations/toutes").text


@pytest.mark.parametrize("change, kind, said", [
    ({"loose": ["a.py"]}, "à valider", "ne sont pas commités (a.py)"), ({"branch": "main"}, "à valider", "n'est plus sur la branche"),
    ({"files": []}, "à valider", "rien n'est commité")])
def test_nothing_is_relaunched_when_the_fix_is_not_safely_committed(app, change, kind, said):
    app.files = ["a.py"]
    main._agent_resumed(app.agent)
    vars(app).update(change)
    app.agent.summary = "RÉPARATION : corrigé — filtre ajouté"
    main._agent_ended(app.agent)
    done = main.repair_log.get(61)
    assert not app.launched and not app.sent and done.kind == kind and said in done.note


def test_an_agent_stopped_after_a_commit_still_shows_its_files(app):
    app.files = ["a.py"]
    main._agent_resumed(app.agent)
    app.agent.status = "arrêté"
    main._agent_ended(app.agent)
    assert (main.repair_log.get(61).kind, main.repair_log.get(61).files) == ("arrêté", ["a.py"]) and not app.launched


def test_a_plain_answer_keeps_the_conclusion_and_prod_is_never_relaunched(app, monkeypatch):
    main._agent_resumed(app.agent)
    app.agent.summary = "Voici le détail demandé."
    main._agent_ended(app.agent)
    kept = main.repair_log.get(61)
    assert (kept.note, kept.ended_at) == ("filtrer dans le code partagé", NOW) and not app.launched  # un run déjà vérifié le reste
    main.repair_log.add(repair(63, padoa_env="prod"))
    c = in_cockpit()
    assert "pas de relance automatique sur prod" in c.post(f"{FICHE}/reparations/63/relancer").text and not app.launched
    with monkeypatch.context() as m:
        m.setattr(main.airflow, "preview", lambda dag_id, env: ActionResult(True, "", kind=ALREADY_RUNNING))
        assert "tourne déjà" in c.post(f"{FICHE}/reparations/61/relancer").text and not app.launched  # un clic lance : jamais un second run
    assert "lancé" in c.post(f"{FICHE}/reparations/61/relancer").text and len(app.launched) == 1
    assert c.post(f"{FICHE}/reparations/99/relancer").status_code == 404


def test_repairs_made_before_the_report_are_read_from_the_chains(app, tmp_path):
    log = Repairs(tmp_path / "ancien.json")
    step = Step("demo_etl_firm", "vert", 35, "non réparé, l'enchaînement continue", repairs=1, repair_run=61, soft=True)
    chain = DagChain(7, "client-demo", "Client Démo", "snap", [step, Step("demo_etl_site", "vert")], NOW)
    log.adopt([chain], main.claude.find, lambda step: "247 lignes non liées")
    log.adopt([chain], main.claude.find, lambda step: "247 lignes non liées")
    assert [(r.agent, r.kind, r.note, r.issue) for r in log.items] == [(61, "à valider", "filtrer dans le code partagé", "247 lignes non liées")]


# --- vérifier, puis valider ou remonter

SUMMARY = """Cause trouvée.

VÉRIFICATION : salariés sans adhérent, attendu proche de 247
```sql
SELECT count(*) AS sans_adherent
FROM patient p
```

**VÉRIFICATION : doublons, attendu 0**

```sql
SELECT 0 AS doublons
```

RÉPARATION : à valider — filtrer dans le code partagé"""
PAGE = {"Origin": "http://testserver"}
CARD = f"{FICHE}/carte/reparations/toutes"


def test_the_agent_writes_the_checks_and_the_card_offers_them(app):
    found = dag_repair.checks(SUMMARY)
    assert [c["title"] for c in found] == ["salariés sans adhérent, attendu proche de 247", "doublons, attendu 0"]
    assert found[0]["sql"] == "SELECT count(*) AS sans_adherent\nFROM patient p" and dag_repair.outcome(SUMMARY)[0] == "à valider"
    c = in_cockpit()
    assert "Demander les requêtes à l'agent" in c.get(CARD).text
    main._agent_resumed(app.agent)
    app.agent.summary = SUMMARY.rsplit("RÉPARATION", 1)[0]  # il répond aux requêtes demandées, sans conclure de nouveau
    main._agent_ended(app.agent)
    kept = main.repair_log.get(61)
    assert kept.checks == found and (kept.kind, kept.ended_at) == ("à valider", NOW)
    page = c.get(CARD).text
    assert "SELECT count(*) AS sans_adherent" in page and "Demander les requêtes" not in page and "Valider la correction" in page


def test_only_a_click_in_the_page_runs_a_check_and_its_result_is_kept_nowhere(app, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(main.client_config, "load", lambda slug: SimpleNamespace(slug=slug))
    monkeypatch.setattr(main.airflow, "source_database", lambda customer: "demo_2026")
    monkeypatch.setattr(main.databases, "ask", lambda config, base_of, sql: asked.append((base_of(), sql)) or main.client_db.Answer("", ("sans_adherent",), (("91827364",),)))
    c, url = in_cockpit(), f"{FICHE}/reparations/61/verifier"
    for path in ("verifier", "requetes", "valider", "remonter"):  # un script, un agent
        assert c.post(f"{FICHE}/reparations/61/{path}", data={"sql": "SELECT 1"}).status_code == 403
    assert not asked
    shown = c.post(url, data={"sql": "SELECT 1"}, headers=PAGE)
    assert "91827364" in shown.text and shown.headers["cache-control"] == "no-store" and asked == [("demo_2026", "SELECT 1")]
    assert "91827364" not in c.get(CARD).text and "91827364" not in (tmp_path / "reparations.json").read_text()
    for tool in ("psql", "vault", "curl"):
        assert f"Bash({tool} *)" in dag_repair.DENIED
    assert "tu ne les lances pas" in dag_repair.ASK_CHECKS


def test_accepting_a_proposal_sends_the_agent_to_apply_it(app, monkeypatch):
    said = []
    monkeypatch.setattr(main.claude, "say", lambda agent, text: said.append((agent, text)) or ActionResult(True, "reparti", simulated=False))
    assert "applique la correction" in in_cockpit().post(f"{FICHE}/reparations/61/valider", headers=PAGE).text
    assert said == [(61, dag_repair.APPLY)] and not app.launched and not app.sent


def test_accepting_a_committed_fix_sends_it_and_relaunches(app, monkeypatch):
    monkeypatch.setattr(main.dag_repair, "revert_problem", lambda repo, on, shas: "")
    main.repair_log.add(repair(61, kind="à valider", commits=["abc"], branch="demo-jalon-3", ended_at=NOW))
    assert "Correction validée" in in_cockpit().post(f"{FICHE}/reparations/61/valider", headers=PAGE).text
    assert app.sent == [("demo-jalon-3", "client-demo")] and len(app.launched) == 1 and main.repair_log.get(61).kind == "corrigé"


@pytest.fixture
def ticket(app, monkeypatch):
    """Une carte Notion pour le DAG, une correction commitée, et un faux Notion."""
    from jarvis.models import Action
    card = Action(title="Injecter les adhérents", injection=True, resources=["firm"], notion_url=f"https://www.notion.so/x-{7:032x}")
    app.written, app.reverted, app.refusal = [], [], ""
    monkeypatch.setattr(main, "_repair_tickets", lambda d, dag_id: [card])
    monkeypatch.setattr(main, "_branch_busy", lambda: "")
    monkeypatch.setattr(main.notion_comment, "write", lambda claude_bin, url, text: app.refusal or app.written.append((url, text)) or "")
    monkeypatch.setattr(main.dag_repair, "revert_problem", lambda repo, on, shas: "")
    monkeypatch.setattr(main.dag_repair, "revert", lambda repo, shas: app.reverted.append(shas) or True)
    main.repair_log.add(repair(61, kind="à valider", commits=["abc"], branch="demo-jalon-3", ended_at=NOW))
    app.form = {"carte": card.ref, "texte": "Des lignes ne sont pas liées.", "retirer": ["abc"]}
    return app


def test_raising_writes_on_the_card_then_removes_the_fix(ticket):
    c = in_cockpit()
    assert "Écrire sur la carte et retirer la correction" in c.get(CARD).text
    assert "retirée du clone" in c.post(f"{FICHE}/reparations/61/remonter", data=ticket.form, headers=PAGE).text
    done = main.repair_log.get(61)
    assert ticket.written[0][1] == "Des lignes ne sont pas liées." and ticket.reverted == [["abc"]] and (done.files, done.commits) == ([], [])
    page = c.get(CARD).text
    assert "Remonté dans Notion" in page and "Valider la correction" not in page and "la carte Notion ↗" in page
    main.dag_watch.watches.append(replace(watch(9, "vert", 0), started_at=datetime.now() + timedelta(minutes=1)))
    assert "Relancé, plus d&#39;erreur" in c.get(CARD).text  # relancé depuis : c'est ce run qui compte


def test_nothing_is_removed_when_notion_refuses_or_the_clone_is_busy(ticket, monkeypatch):
    c, url = in_cockpit(), f"{FICHE}/reparations/61/remonter"
    ticket.refusal = "Notion a refusé le commentaire"
    assert "Le code n&#39;a pas bougé" in c.post(url, data=ticket.form, headers=PAGE).text
    ticket.refusal = ""
    monkeypatch.setattr(main, "_branch_busy", lambda: "un DAG suivi tourne encore")
    assert "un DAG suivi tourne encore" in c.post(url, data=ticket.form, headers=PAGE).text
    assert "Choisis la carte" in c.post(url, data={**ticket.form, "texte": " "}, headers=PAGE).text
    assert not ticket.written and not ticket.reverted and main.repair_log.get(61).raised_at is None


def test_a_revert_keeps_history_and_the_work_in_progress(tmp_path):
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=x", "-c", "user.email=x@x", *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q", "-b", "demo")
    git("config", "user.name", "x"), git("config", "user.email", "x@x")
    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text("avant\n")
    git("add", "."), git("commit", "-qm", "départ")
    start = dag_repair.head(tmp_path)
    for n in (1, 2):
        (tmp_path / "a.py").write_text(f"après {n}\n")
        git("commit", "-qam", f"correction {n}")
    (tmp_path / "b.py").write_text("en cours\n")
    shas = dag_repair.commits(tmp_path, start)
    assert len(shas) == 2 and "correction 1" in dag_repair.patch(tmp_path, shas)
    assert dag_repair.revert_problem(tmp_path, "demo", shas) == "" and "est sur demo" in dag_repair.revert_problem(tmp_path, "autre", shas)
    (tmp_path / "a.py").write_text("retouché\n")
    assert "non commitées" in dag_repair.revert_problem(tmp_path, "demo", shas) and not dag_repair.revert(tmp_path, shas)
    assert dag_repair.commits(tmp_path, start) == shas and (tmp_path / "a.py").read_text() == "retouché\n"  # rien n'a bougé
    git("checkout", "a.py")
    assert dag_repair.revert(tmp_path, shas)
    assert (tmp_path / "a.py").read_text() == "avant\n" and (tmp_path / "b.py").read_text() == "en cours\n" and len(dag_repair.commits(tmp_path, start)) == 4


def test_only_the_ticked_commits_go_and_the_clone_is_checked_again(ticket, monkeypatch):
    c, url = in_cockpit(), f"{FICHE}/reparations/61/remonter"
    states = iter(["", "un DAG suivi tourne encore"])  # un DAG part pendant que Notion répond
    monkeypatch.setattr(main, "_branch_busy", lambda: next(states))
    assert "pas été retirée du clone (un DAG suivi tourne encore)" in c.post(url, data=ticket.form, headers=PAGE).text and not ticket.reverted
    monkeypatch.setattr(main, "_branch_busy", lambda: "")
    main.repair_log.add(repair(61, kind="à valider", commits=["abc", "à moi"], branch="demo-jalon-3", ended_at=NOW))
    c.post(url, data=ticket.form, headers=PAGE)
    assert ticket.reverted == [["abc"]]


def test_commits_of_another_branch_are_not_the_agent_s(app, monkeypatch):
    seen = []
    step = SimpleNamespace(repair_run=61, repair_base="depart", soft=False)
    monkeypatch.setattr(main.dag_chains, "repairing", lambda: [(SimpleNamespace(slug="client-demo"), step)])
    monkeypatch.setattr(main.dag_chains, "repair_ended", lambda *a: False)
    monkeypatch.setitem(main._repair_starts, 61, ("branche-de-depart", {}))
    monkeypatch.setattr(main.dag_repair, "branch", lambda repo: "autre-branche")
    monkeypatch.setattr(main.dag_repair, "commits", lambda repo, base: seen.append(base) or [])
    main._agent_ended(app.agent)
    assert seen == [""]


# --- requêtes écrites d'avance, rapport qui se relit

@pytest.fixture
def writer(app, monkeypatch):
    """L'agent #61 repris par Jarvis : app.said garde ce qu'on lui demande, app.answers(texte) finit son passage."""
    app.said, app.told = [], []

    def say(agent, text):
        app.said.append(text)
        main._agent_resumed(app.agent)
        app.agent.passages.append({"summary": app.agent.summary})
        app.agent.status, app.agent.summary, app.agent.ended_at = "en cours", "", None
        return ActionResult(True, "reparti", simulated=False)

    def answers(text, status="terminé"):
        app.agent.status, app.agent.summary, app.agent.ended_at = status, text, datetime.now()
        main.claude.on_end(app.agent)

    app.answers = answers
    monkeypatch.setattr(main, "_asking", set())
    monkeypatch.setattr(main.claude, "say", say)
    monkeypatch.setattr(main.notifications, "add", lambda *args: app.told.append(args[3]))
    return app


def test_missing_checks_are_asked_once_and_ready_before_the_report_is_opened(writer):
    main._prepare_missing_checks()
    main._prepare_missing_checks()
    assert writer.said == [dag_repair.ASK_CHECKS]
    c, url = in_cockpit(), f"{FICHE}/reparations/61"
    page = c.get(CARD).text
    assert "L'agent écrit les requêtes" in page.replace("&#39;", "'") and "every 3s" in page and "Valider la correction" not in page
    assert c.get(url).status_code == 204  # rien de neuf : la page garde ce qu'elle montre
    writer.files = [FIX]  # un autre agent a commité entre-temps : ce passage-ci n'en tire rien
    writer.answers(SUMMARY.rsplit("RÉPARATION", 1)[0])
    kept = main.repair_log.get(61)
    assert len(kept.checks) == 2 and (kept.kind, kept.commits, kept.ended_at) == ("à valider", [], NOW) and not writer.sent and not writer.launched
    assert writer.told == ["Requêtes prêtes · demo_etl_firm"] and len(writer.said) == 1
    section = c.get(url).text
    assert section.lstrip().startswith("<section") and "SELECT count(*) AS sans_adherent" in section and "every 3s" not in section
    assert "Le filtre manque." in section  # le compte rendu montré reste celui de sa conclusion


def test_the_agent_can_say_that_no_check_is_needed(writer):
    main._prepare_checks(61)
    writer.answers("VÉRIFICATION : inutile — la jointure manque dans le code.")
    page = in_cockpit().get(CARD).text
    assert "Aucune requête nécessaire : la jointure manque dans le code." in page and "Demander les requêtes" not in page and "Ta propre requête" in page
    assert dag_repair.checks("VÉRIFICATION : inutile — rien à prouver") == [] and dag_repair.no_check(SUMMARY) == ""


def test_an_interrupted_request_changes_nothing_and_can_be_asked_again(writer):
    main._prepare_checks(61)
    writer.answers("Délai dépassé", status="échec")
    kept = main.repair_log.get(61)
    assert kept.kind == "à valider" and kept.asked and len(writer.said) == 1  # Jarvis ne redemande pas seul
    c = in_cockpit()
    assert "Demander les requêtes" in c.get(CARD).text
    answer = c.post(f"{FICHE}/reparations/61/requetes", headers=PAGE)
    assert "écrit les requêtes" in answer.text and answer.headers["HX-Trigger"] == "ck-discussion" and len(writer.said) == 2


def test_a_first_conclusion_without_checks_asks_for_them(writer):
    main.repair_log.add(repair(61, kind="", ended_at=None))
    writer.answers("RÉPARATION : à valider — filtrer")  # sans enchaînement ni reprise : la réparation n'est pas conclue
    assert not writer.said
    main.repair_log.conclude(61, "corrigé", "clé absente", [], "b", [], [])
    main._prepare_checks(61)
    assert not writer.said  # corrigé et vérifié par la relance : pas de requête à lancer
    main.repair_log.conclude(61, "hors code", "table vide", [], "b", [], [])
    main._prepare_checks(61)
    assert writer.said == [dag_repair.ASK_CHECKS]


def test_a_second_click_leaves_the_pass_in_progress_alone(writer):
    main._prepare_checks(61)
    answer = in_cockpit().post(f"{FICHE}/reparations/61/requetes", headers=PAGE).text.replace("&#39;", "'")
    assert "travaille déjà" in answer and "écrit les requêtes" in answer
    assert main._asking == {61} and main.repair_log.get(61).asked and len(writer.said) == 1


def test_a_new_conclusion_drops_the_checks_of_the_old_cause(writer):
    main.repair_log.keep_checks(61, dag_repair.checks(SUMMARY), "")
    main.repair_log.checks_asked(main.repair_log.get(61))
    main._agent_resumed(writer.agent)
    writer.answers("Autre cause.\nRÉPARATION : hors code — table vide")
    kept = main.repair_log.get(61)
    assert (kept.kind, kept.checks) == ("hors code", []) and writer.said == [dag_repair.ASK_CHECKS]


# --- arrêt pendant une réparation, corrections laissées sans commit, deux agents dans le clone

@pytest.fixture
def repo(app, monkeypatch, tmp_path):
    """Le même écran, sur un vrai clone git (branche « demo-jalon-3 »)."""
    import subprocess
    monkeypatch.undo()  # les fonctions git de dag_repair redeviennent les vraies ; le reste est refait ici
    git = lambda *args: subprocess.run(["git", "-C", str(clone), *args], check=True, capture_output=True, text=True).stdout
    clone = tmp_path / "clone"
    clone.mkdir()
    git("init", "-q", "-b", "demo-jalon-3"), git("config", "user.email", "t@t"), git("config", "user.name", "t")
    (clone / "a.py").write_text("A = 1\n"), (clone / "b.py").write_text("B = 1\n")
    git("add", "."), git("commit", "-qm", "départ")
    launched, sent = [], []
    monkeypatch.setattr(main, "repair_log", Repairs(tmp_path / "vraies.json"))
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "vraies-chaines.json", lambda dag, env, slug, card: launched.append(dag) or
                        (ActionResult(True, "lancé", simulated=False), SimpleNamespace(id=1, status="suivi en cours", summary="", running=True))))
    monkeypatch.setattr(main, "_repair_followups", {})
    monkeypatch.setattr(main, "_repair_starts", {})
    monkeypatch.setattr(main.claude, "orchestrator_dir", clone)
    monkeypatch.setattr(main.dag_watch, "watches", [])
    monkeypatch.setattr(main, "_launch_watched", lambda dag, env, d, card: launched.append(dag) or (ActionResult(True, "lancé", simulated=False), None))
    monkeypatch.setattr(main.branch_prs, "update_later", lambda *args: sent.append(args[0]))
    agent = AgentRun(id=61, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=NOW, status="en cours", about="client-demo", category=dag_repair.CATEGORY)
    monkeypatch.setattr(main.claude, "runs", [agent])
    step = Step("demo_etl_firm", "en réparation", repairs=1, repair_run=61, repair_base=git("rev-parse", "HEAD").strip(), message="Tâche load en échec.")
    chain = DagChain(1, "client-demo", "Client Démo", "snap", [step, Step("demo_etl_site")], NOW, repair=True)
    main.dag_chains.chains.append(chain)

    def begin():
        main._repair_starts[61] = ("demo-jalon-3", dag_repair.dirty_state(clone))
        main.repair_log.add(Repair(61, "client-demo", "demo_etl_firm", "snap", NOW, "Tâche load en échec."))

    def finish(summary, status="terminé"):
        agent.summary, agent.status, agent.ended_at = summary, status, datetime.now()
        main._agent_ended(agent)
        return main.repair_log.get(61)
    return SimpleNamespace(path=clone, git=git, launched=launched, sent=sent, agent=agent, chain=chain, begin=begin, finish=finish)


APPLIED = "Fait.\nRÉPARATION : corrigé — clé ajoutée"
PROPOSED = "Voici.\nRÉPARATION : à valider — clé à ajouter"


def test_a_repair_whose_chain_was_stopped_still_reaches_its_report_without_relaunching(repo, demo_today):
    repo.begin()
    main.dag_chains.stop(1)
    (repo.path / "a.py").write_text("A = 2\n"), repo.git("commit", "-qam", "clé ajoutée")
    done = repo.finish(APPLIED)
    assert done.ended_at and done.files == ["a.py"] and len(done.commits) == 1 and not repo.launched and not repo.sent  # arrêté par la personne : rien ne part seul
    assert main._repair_rows("client-demo")[0].can_accept and "Valider la correction" in in_cockpit().get(CARD).text
    first = done.ended_at
    main._agent_ended(repo.agent)  # la même fin vue deux fois
    assert main.repair_log.get(61).ended_at == first and repo.chain.status == "arrêtée à la main"


def test_a_repair_left_behind_by_a_restart_is_not_working_for_ever(repo, demo_today):
    repo.begin()
    main.dag_chains.stop(1)
    main._repair_starts.clear()
    repo.agent.status, repo.agent.ended_at = "interrompu", NOW  # Jarvis relancé : l'agent n'a pas fini
    main.repair_log.add(repair(62, kind="", ended_at=None))  # celui-ci n'est même plus dans la liste des agents
    main._reconcile_repairs()
    assert [main.repair_log.get(n).kind for n in (61, 62)] == ["arrêté", "arrêté"] and not repo.launched and not repo.sent


def test_a_fix_the_agent_had_left_uncommitted_goes_once_it_commits_it(repo, demo_today):
    repo.begin()
    (repo.path / "a.py").write_text("A = 2\n")
    assert repo.finish(PROPOSED).loose == ["a.py"] and not repo.launched
    main._agent_resumed(repo.agent)  # « Valider la correction » : il committe ce qu'il avait déjà écrit
    repo.git("commit", "-qam", "clé ajoutée")
    done = repo.finish(APPLIED)
    assert (done.kind, done.files, done.loose) == ("corrigé", ["a.py"], []) and repo.launched == ["demo_etl_firm"] and repo.sent == ["demo-jalon-3"]


@pytest.mark.parametrize("when", ["avant la réparation", "après l'agent", "autre fichier"])
def test_what_the_person_was_editing_never_leaves_with_the_fix(repo, demo_today, when):
    """Un fichier que la personne modifiait aussi, commité par l'agent : rien n'est envoyé, elle regarde d'abord."""
    if when == "avant la réparation":
        (repo.path / "a.py").write_text("A = 1\nA_MOI = 1\n")
    if when == "autre fichier":
        (repo.path / "b.py").write_text("B = 1\nA_MOI = 1\n")
    repo.begin()
    (repo.path / "a.py").write_text((repo.path / "a.py").read_text().replace("A = 1", "A = 2"))
    repo.finish(PROPOSED)
    if when == "après l'agent":
        (repo.path / "a.py").write_text("A = 2\nA_MOI = 1\n")
    main._agent_resumed(repo.agent)
    repo.git("commit", "-qam", "clé ajoutée")
    done = repo.finish(APPLIED)
    assert done.kind == "à valider" and ("b.py" if when == "autre fichier" else "a.py") in done.note and not repo.launched and not repo.sent


def test_two_repair_agents_never_share_the_clone(repo, demo_today, monkeypatch, tmp_path):
    """Chacun prendrait les commits de l'autre pour les siens : la seconde réparation ne part pas, et c'est dit."""
    asked = []
    monkeypatch.setattr(main.claude, "problem", lambda: None)
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="demo-jalon-3", version="x"))
    monkeypatch.setattr(main.dag_repair, "prepare", lambda *a: (tmp_path / "fiche.md", None))
    monkeypatch.setattr(main.claude, "launch_about", lambda *a, **k: asked.append(a) or ActionResult(True, "ouvert", False, "70"))
    chain, step = SimpleNamespace(slug="client-demo", padoa_env="snap", id=2, running=True), Step("demo_etl_site", "en réparation", repairs=1)
    ended = SimpleNamespace(dag_id="demo_etl_site", run_id="r", status="en échec ou incomplet", summary="")
    run, _, why = main._start_repair(chain, step, ended)
    assert run is None and "un agent de réparation travaille dans le clone" in why and not asked
    repo.agent.status = "terminé"
    main.repair_log.add(repair(63, kind=dag_repair.TO_VALIDATE, files=[]))
    assert main._start_repair(chain, step, ended)[0] == 70
    repo.agent.status = "en cours"
    said = in_cockpit().post(f"{FICHE}/reparations/63/valider", headers=PAGE).text
    assert "un agent de réparation travaille dans le clone" in said
