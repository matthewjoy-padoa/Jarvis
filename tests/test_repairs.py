"""Rapport des réparations (repairs.py) : cause, changement, relance, et ce qu'il reste à faire."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis import dag_repair, main, repairs
from jarvis.repairs import Repair, Repairs
from jarvis.sources import ActionResult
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
    assert "Relancer pour vérifier" in card and "La table manque." in card
    live = c.get(f"{FICHE}/en-cours").text
    assert "Pas un problème de code : 1" in live and "demo_etl_firm : pas un problème de code" in live and f"{FICHE}/carte/reparations/toutes" in live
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


def test_a_plain_answer_keeps_the_conclusion_and_prod_is_never_relaunched(app):
    main._agent_resumed(app.agent)
    app.agent.summary = "Voici le détail demandé."
    main._agent_ended(app.agent)
    kept = main.repair_log.get(61)
    assert (kept.note, kept.ended_at) == ("filtrer dans le code partagé", NOW) and not app.launched  # un run déjà vérifié le reste
    main.repair_log.add(repair(63, padoa_env="prod"))
    c = in_cockpit()
    assert "pas de relance automatique sur prod" in c.post(f"{FICHE}/reparations/63/relancer").text and not app.launched
    assert "lancé" in c.post(f"{FICHE}/reparations/61/relancer").text and len(app.launched) == 1
    assert c.post(f"{FICHE}/reparations/99/relancer").status_code == 404


def test_repairs_made_before_the_report_are_read_from_the_chains(app, tmp_path):
    log = Repairs(tmp_path / "ancien.json")
    step = Step("demo_etl_firm", "vert", 35, "non réparé, l'enchaînement continue", repairs=1, repair_run=61, soft=True)
    chain = DagChain(7, "client-demo", "Client Démo", "snap", [step, Step("demo_etl_site", "vert")], NOW)
    log.adopt([chain], main.claude.find, lambda step: "247 lignes non liées")
    log.adopt([chain], main.claude.find, lambda step: "247 lignes non liées")
    assert [(r.agent, r.kind, r.note, r.issue) for r in log.items] == [(61, "à valider", "filtrer dans le code partagé", "247 lignes non liées")]
