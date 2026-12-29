"""Enchaînement de DAG : dans l'ordre, le suivant seulement si le précédent finit vert. Aucun appel réseau, données fictives."""

import json
import sys
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from jarvis import main
from jarvis.models import Deployment
from jarvis.sources.dag_chain import ChainRunner
from jarvis.sources.dag_watch import DagWatcher
from jarvis.sources.notifications import NotificationStore

DAGS = ["acme-etl-firm", "acme-etl-employee", "acme-etl-visit"]


class FakeLaunch:
    """Lancement de Jarvis remplacé : note les DAG partis, renvoie un suivi (ou rien en simulation, ou un refus)."""

    def __init__(self, watched=True, refuse=""):
        self.launched, self.watched, self.refuse = [], watched, refuse

    def __call__(self, dag_id, padoa_env, slug, card):
        if dag_id == self.refuse:
            return SimpleNamespace(ok=False, message="absent de cet Airflow"), None
        self.launched.append(dag_id)
        watch = SimpleNamespace(id=len(self.launched), status="suivi en cours", summary="", running=True) if self.watched else None
        return SimpleNamespace(ok=True, message="lancé"), watch


def end(runner, watch_id, status, summary=""):
    runner.watch_ended(SimpleNamespace(id=watch_id, status=status, summary=summary, running=False))


def test_the_next_dag_waits_for_a_green_one(tmp_path):
    launch, notes = FakeLaunch(), NotificationStore(tmp_path / "notifications.json")
    runner = ChainRunner(tmp_path / "chaines.json", launch, notes)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    assert launch.launched == DAGS[:1] and [s.status for s in chain.steps] == ["en cours", "en attente", "en attente"]
    end(runner, 1, "vert")
    assert launch.launched == DAGS[:2] and chain.running
    end(runner, 2, "vert")
    end(runner, 3, "vert")
    assert launch.launched == DAGS and chain.status == "terminée" and chain.group == "done"
    assert [n.title for n in notes.all()] == ["Enchaînement #1 terminée · snap"]


def test_a_failed_dag_stops_the_chain(tmp_path):
    launch, notes = FakeLaunch(), NotificationStore(tmp_path / "notifications.json")
    runner = ChainRunner(tmp_path / "chaines.json", launch, notes)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    end(runner, 1, "en échec ou incomplet", "❌ 2 tâches en échec")
    assert launch.launched == DAGS[:1] and chain.status == "arrêtée à l'étape 1" and chain.group == "ko"
    assert [s.status for s in chain.steps] == ["en échec ou incomplet", "non lancé", "non lancé"]
    note = notes.all()[0]
    assert note.level == "urgent" and "2 DAG suivant(s) non lancé(s)" in note.detail and "2 tâches en échec" in note.detail
    end(runner, 1, "vert")  # une fin rejouée ne relance rien
    assert launch.launched == DAGS[:1]


def test_a_refused_launch_stops_the_chain(tmp_path):
    launch = FakeLaunch(refuse=DAGS[1])
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    end(runner, 1, "vert")
    assert chain.status == "arrêtée à l'étape 2" and chain.steps[1].message == "absent de cet Airflow" and launch.launched == DAGS[:1]


def test_stopping_keeps_the_next_dags_from_starting(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    assert runner.stop(chain.id) and not runner.stop(chain.id)
    end(runner, 1, "vert")
    assert launch.launched == DAGS[:1] and chain.status == "arrêtée à la main" and chain.steps[2].status == "non lancé"


def test_simulated_launches_run_to_the_end(tmp_path):
    launch = FakeLaunch(watched=False)
    chain = ChainRunner(tmp_path / "chaines.json", launch).start("acme", "Acme", "snap", DAGS)
    assert launch.launched == DAGS and chain.status == "terminée" and chain.simulated


def test_chains_survive_a_restart_and_missed_ends_are_caught_up(tmp_path):
    launch = FakeLaunch()
    ChainRunner(tmp_path / "chaines.json", launch).start("acme", "Acme", "snap", DAGS)
    again = ChainRunner(tmp_path / "chaines.json", launch)
    chain = again.get(1)
    assert chain.running and chain.steps[0].watch_id == 1
    again.reconcile(lambda watch_id: SimpleNamespace(id=watch_id, status="suivi en cours", summary="", running=True))
    assert launch.launched == DAGS[:1]  # suivi encore en cours : rien à rattraper
    again.reconcile(lambda watch_id: SimpleNamespace(id=watch_id, status="vert", summary="", running=False))
    assert launch.launched == DAGS[:2]
    again.reconcile(lambda watch_id: None)
    assert chain.status == "arrêtée à l'étape 2" and chain.steps[1].status == "suivi introuvable"


def test_a_real_watch_ending_green_starts_the_next_dag(tmp_path):
    """Avec le vrai DagWatcher : le faux air.py sort en 0 (vert) pour le premier DAG, en 1 pour le deuxième."""
    code = "import sys; sys.exit(0 if sys.argv[2].endswith('firm') else 1)"
    watcher = DagWatcher(tmp_path, None, {"AIRFLOW_URL": "http://airflow.test"}, command=[sys.executable, "-c", code])
    runs = iter(range(1, 9))

    def launch(dag_id, padoa_env, slug, card):
        return SimpleNamespace(ok=True, message=""), watcher.start(slug, "Acme", "acme", dag_id, f"manual__{next(runs)}", padoa_env, card)

    runner = ChainRunner(tmp_path / "chaines.json", launch)
    watcher.on_end = runner.watch_ended
    chain = runner.start("acme", "Acme", "snap", DAGS)
    limit = time.time() + 15
    while chain.running and time.time() < limit:
        time.sleep(0.05)
    assert chain.status == "arrêtée à l'étape 2"
    assert [s.status for s in chain.steps] == ["vert", "en échec ou incomplet", "non lancé"] and len(watcher.watches) == 2


# ---------------------------------------------------------------- Pages
@pytest.fixture
def app(tmp_path, monkeypatch):
    d = Deployment(slug="acme", client="Acme", software="Uegar", orchestrator=["acme"])
    catalogue = tmp_path / "catalogue.json"
    catalogue.write_text(json.dumps({"clients": {"acme": {"dags": {dag: {"type": "etl", "ressources": [dag.rsplit("-", 1)[1]]} for dag in DAGS}}}}))
    monkeypatch.setattr(main.dag_catalogue, "CATALOGUE", catalogue)
    monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == "acme" else None)
    monkeypatch.setattr(main.fiches, "list_deployments", lambda: [d])
    monkeypatch.setattr(main, "dag_chains", ChainRunner(tmp_path / "chaines.json", main.dag_chains.launch))
    return TestClient(main.app)


def test_the_injections_tab_offers_the_chain(app):
    html = app.get("/deploiements/acme/injections").text
    assert "Enchaîner plusieurs DAG" in html and 'hx-post="/actions/chaine/acme"' in html
    assert all(f'name="dag_id" value="{dag}"' in html for dag in DAGS)


def test_a_chain_follows_the_click_order_and_shows_on_the_agents_page(app, fake_airflow):
    wanted = [DAGS[2], DAGS[0]]
    r = app.post("/actions/chaine/acme", data={"padoa_env": "snap", "dag_id": [DAGS[0], DAGS[2]], "ordre": ",".join(wanted)})
    assert "Enchaînement #1 lancé sur snap" in r.text and f"{DAGS[2]} → {DAGS[0]}" in r.text
    assert [s.dag_id for s in main.dag_chains.get(1).steps] == wanted
    assert fake_airflow.runs[0].dag_id == DAGS[2]  # le premier cliqué part d'abord ; le second attend la fin de son suivi
    page = app.get("/agents").text
    assert 'id="chaine-1"' in page and DAGS[2] in page and "/agents/chaines/1/arreter" in page  # en cours : arrêtable


def test_a_chain_without_airflow_starts_nothing(app):
    r = app.post("/actions/chaine/acme", data={"padoa_env": "snap", "dag_id": [DAGS[0], DAGS[2]], "ordre": f"{DAGS[0]},{DAGS[2]}"})
    assert "Airflow non configuré" in r.text and "Simulation" not in r.text


@pytest.mark.parametrize(("data", "why"), [
    ({"padoa_env": "snap", "dag_id": [DAGS[0]]}, "au moins deux DAG"),
    ({"padoa_env": "prod", "dag_id": DAGS}, "jamais en prod"),
    ({"padoa_env": "ailleurs", "dag_id": DAGS}, "Stack inconnue"),
    ({"padoa_env": "snap", "dag_id": [DAGS[0], "autre-etl-firm"]}, "n&#39;est pas un DAG de Acme"),
])
def test_a_wrong_chain_starts_nothing(app, data, why):
    r = app.post("/actions/chaine/acme", data=data)
    assert why in r.text and not main.dag_chains.chains


def test_stopping_an_unknown_chain_is_a_404(app):
    assert app.post("/agents/chaines/9/arreter").status_code == 404


def test_a_chain_stopped_on_a_green_dag_with_a_failed_task_can_be_continued(tmp_path):
    """Un DAG qu'Airflow dit vert mais dont une tâche a échoué arrête la chaîne, qui propose alors de passer outre :
    « Continuer » lance les DAGs restants, dans l'ordre, sans relancer celui-là."""
    launch, notes = FakeLaunch(), NotificationStore(tmp_path / "notifications.json")
    runner = ChainRunner(tmp_path / "chaines.json", launch, notes)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    assert not chain.paused and not chain.resumable and runner.resume(chain.id) == (False, "Enchaînement #1 : il tourne déjà.")
    end(runner, 1, "en échec ou incomplet", "⚠️ etl-firm vert mais incomplet : 1 tâche(s) en échec ou bloquée(s) · voir le rapport")
    assert chain.status == "arrêtée à l'étape 1" and chain.paused and chain.left == DAGS[1:] and chain.stopped_step.dag_id == DAGS[0]
    ok, said = runner.resume(chain.id)
    assert ok and said == "Enchaînement #1 repris sur snap : acme-etl-employee → acme-etl-visit."
    assert launch.launched == DAGS[:2] and chain.running and not chain.paused  # le DAG qui a arrêté la chaîne n'est pas relancé
    assert [s.status for s in chain.steps] == ["en échec ou incomplet", "en cours", "en attente"]
    end(runner, 2, "vert")
    end(runner, 3, "vert")
    assert launch.launched == DAGS and chain.status == "terminée" and not chain.resumable
    assert [n.title for n in notes.all()] == ["Enchaînement #1 terminée · snap", "Enchaînement #1 arrêtée à l'étape 1 · snap"]  # la fin de la reprise est notifiée aussi
    assert runner.resume(chain.id) == (False, "Enchaînement #1 : plus aucun DAG à lancer.") and runner.resume(99) == (False, "Enchaînement #99 inconnu.")
    again = ChainRunner(tmp_path / "chaines.json", launch, notes)  # relu du disque : la reprise est gardée
    assert again.get(chain.id).resumed == 1 and again.get(chain.id).status == "terminée"


def test_a_really_failed_dag_is_not_offered_as_a_pause_but_its_chain_can_still_be_continued(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    end(runner, 1, "vert")
    end(runner, 2, "en échec ou incomplet", "❌ etl-employee en échec · voir le rapport")
    assert not chain.paused and chain.resumable and chain.left == DAGS[2:] and chain.stopped_step.dag_id == DAGS[1]
    assert runner.resume(chain.id)[0] and launch.launched == DAGS


def test_a_paused_chain_can_be_left_there_and_still_continued_later(tmp_path):
    """« Ne pas continuer » : la suite ne part pas, la chaîne n'attend plus de décision (elle quitte la tête de « En cours »),
    mais la carte du suivi peut encore la continuer."""
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    assert runner.abandon(chain.id) == (False, "Enchaînement #1 : il n'attend pas de décision.")  # elle tourne
    end(runner, 1, "en échec ou incomplet", "⚠️ etl-firm vert mais incomplet : 1 tâche(s) en échec ou bloquée(s) · voir le rapport")
    assert runner.abandon(chain.id) == (True, "Enchaînement #1 non continué : acme-etl-employee, acme-etl-visit ne sont pas lancés.")
    assert chain.abandoned and not chain.paused and chain.resumable and launch.launched == DAGS[:1]
    assert ChainRunner(tmp_path / "chaines.json", launch).get(chain.id).abandoned  # gardé sur le disque
    assert runner.abandon(chain.id)[0] is False and runner.abandon(99) == (False, "Enchaînement #99 inconnu.")
    assert runner.resume(chain.id)[0] and not chain.abandoned and launch.launched == DAGS[:2]


# ------------------------------------------------------------ « Réparer seul »
FAILED = "en échec ou incomplet"


def test_a_chain_launched_with_repair_hands_a_failed_dag_to_an_agent_then_reruns_it(tmp_path):
    launch, notes = FakeLaunch(), NotificationStore(tmp_path / "notifications.json")
    asked = []
    runner = ChainRunner(tmp_path / "chaines.json", launch, notes, repairer=lambda chain, step, watch: (asked.append(step.dag_id) or 40 + len(asked), "abc123", ""))
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED, "Tâche transform en échec.")
    first = chain.steps[0]  # en échec : pas d'arrêt, un agent de réparation, la chaîne attend
    assert chain.running and chain.repairing is first and (first.status, first.repairs, first.repair_run, first.repair_base) == ("en réparation", 1, 41, "abc123")
    assert launch.launched == ["acme-etl-firm"] and not notes.all()
    assert not runner.repair_ended(99, True, "")  # un autre agent : rien
    assert runner.repair_ended(41, True, "clé absente du mapping du client")  # correctif sûr : le DAG repart, pas le suivant
    assert launch.launched == ["acme-etl-firm", "acme-etl-firm"] and (first.status, first.watch_id, first.repair_note) == ("en cours", 2, "clé absente du mapping du client")
    end(runner, 2, "vert")
    assert first.status == "vert" and launch.launched[-1] == "acme-etl-employee"
    # l'état survit à un redémarrage
    kept = ChainRunner(tmp_path / "chaines.json", launch).get(chain.id)
    assert kept.repair and kept.steps[0].repairs == 1 and kept.steps[0].repair_base == "abc123"

    # second DAG : l'agent finit sans correctif sûr (code partagé) : arrêt, à valider, puis « Relancer et continuer »
    end(runner, 3, FAILED, "Tâche load en échec.")
    assert runner.repair_ended(42, False, "code partagé touché : src/lib/steps/load.py")
    second = chain.steps[1]
    assert not chain.running and chain.to_validate and second.status == "réparation à valider" and chain.steps[2].status == "non lancé"
    assert "réparation à valider" in notes.all()[0].detail and "code partagé touché" in notes.all()[0].detail
    assert not chain.paused  # pas la pause du « vert mais incomplet » : ici on relance, on ne passe pas outre
    done, said = runner.rerun(chain.id)
    assert done and "acme-etl-employee relancé" in said and chain.running and launch.launched[-1] == "acme-etl-employee" and second.status == "en cours"
    assert runner.rerun(chain.id) == (False, f"Enchaînement #{chain.id} : il tourne déjà.") and runner.rerun(99)[0] is False

    # deux réparations au plus par DAG : au troisième échec du même DAG, la chaîne s'arrête comme avant
    end(runner, 4, FAILED)  # deuxième réparation de employee
    assert second.repairs == 2 and runner.repair_ended(43, True, "second correctif")
    end(runner, 5, FAILED, "Toujours en échec.")
    assert not chain.running and second.status == FAILED and asked == ["acme-etl-firm", "acme-etl-employee", "acme-etl-employee"]


def test_without_the_option_or_when_repair_cannot_start_the_chain_stops_as_before(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "a.json", launch, repairer=lambda chain, step, watch: (1, "abc", ""))
    plain = runner.start("acme", "Acme", "snap", DAGS)  # sans « Réparer seul »
    end(runner, 1, FAILED)
    assert not plain.running and plain.steps[0].status == FAILED and plain.steps[0].repairs == 0

    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "b.json", launch, repairer=lambda chain, step, watch: (None, "", "le clone est sur main"))
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED, "Tâche transform en échec.")
    assert not chain.running and chain.steps[0].status == FAILED  # pas de réparation possible : arrêt, et la raison
    assert chain.steps[0].message == "Tâche transform en échec. Pas de réparation automatique : le clone est sur main."
    assert chain.steps[0].repairs == 0  # aucun agent n'est parti : ce n'est pas une tentative

    def boom(chain, step, watch):
        raise RuntimeError("clone illisible")
    runner = ChainRunner(tmp_path / "c.json", FakeLaunch(), repairer=boom)
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    assert not chain.running and "Pas de réparation automatique : RuntimeError." in chain.steps[0].message


def test_a_chain_stopped_by_hand_or_a_lost_repair_does_not_restart_alone(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda chain, step, watch: (7, "abc", ""))
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    assert runner.repairing() == [(chain, chain.steps[0])]
    assert runner.stop(chain.id) and chain.steps[0].status == "réparation abandonnée"
    assert not runner.repair_ended(7, True, "corrigé") and launch.launched == ["acme-etl-firm"]  # l'agent finit : rien ne repart

    other = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 2, FAILED)
    runner.interrupt_repair(other, other.steps[0], "Jarvis a été relancé pendant la réparation")
    assert not other.running and other.to_validate and other.steps[0].message == "Jarvis a été relancé pendant la réparation"


def test_a_chain_that_moved_on_after_a_repair_to_validate_does_not_go_back(tmp_path):
    """« Relancer et continuer » ne vaut que tant que rien n'est parti après le DAG arrêté : une chaîne continuée en passant
    outre, puis finie ou arrêtée plus loin, n'est plus « à valider » et ne relance pas une étape passée."""
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda chain, step, watch: (7, "abc", ""))
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    runner.repair_ended(7, False, "question : quelle valeur ?")
    assert chain.to_validate and chain.rerunnable
    assert runner.resume(chain.id)[0]  # « Passer outre » : la suite part
    end(runner, 2, "vert")
    end(runner, 3, "vert")
    assert chain.status == "terminée" and not chain.to_validate and not chain.rerunnable
    assert runner.rerun(chain.id)[0] is False and launch.launched == DAGS  # rien ne repart

    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "autre.json", launch, repairer=lambda chain, step, watch: (8, "abc", ""))
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    runner.repair_ended(8, False, "question")
    runner.resume(chain.id)
    runner.stop(chain.id)  # arrêtée à la main pendant l'étape 2, qui tourne encore
    done, said = runner.rerun(chain.id)
    assert not done and "d'autres DAGs sont partis après acme-etl-firm" in said and launch.launched == DAGS[:2]


def test_an_agent_that_ends_before_its_number_is_recorded_is_caught_and_a_sheet_being_written_is_known(tmp_path):
    seen, preparing = [], []
    runner = ChainRunner(tmp_path / "chaines.json", FakeLaunch())
    runner.repairer = lambda chain, step, watch: (preparing.append(runner.is_preparing(step)) or (9, "abc", ""))
    runner.repair_started = seen.append
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    assert seen == [9] and preparing == [True] and not runner.is_preparing(chain.steps[0])  # noté, puis signalé : main rejoue une fin déjà passée


def test_a_green_dag_with_non_blocking_errors_goes_to_the_agent_and_never_blocks_the_chain_for_nothing(tmp_path):
    """« Réparer seul » lit aussi le compte rendu d'un DAG vert (reviewer) : des lignes non liées par un lien obligatoire le
    confient à l'agent avant la suite. Réparé : il est relancé. Pas réparé et rien touché : la chaîne continue, c'était
    non bloquant. Clone touché sans correctif sûr : elle s'arrête, comme pour un échec."""
    launch, issues, asked = FakeLaunch(), {"v": "12 lignes non liées par un lien obligatoire"}, []
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda chain, step, watch: (asked.append((step.dag_id, step.soft)) or 50 + len(asked), "abc", ""))
    runner.reviewer = lambda watch: issues["v"]
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, "vert")
    first = chain.steps[0]
    assert (first.status, first.soft, first.message, first.repair_run) == ("en réparation", True, issues["v"], 51) and launch.launched == DAGS[:1]
    assert asked == [("acme-etl-firm", True)]
    assert runner.repair_ended(51, True, "clé de rattachement corrigée")  # corrigé : le même DAG repart
    assert launch.launched == ["acme-etl-firm", "acme-etl-firm"]
    issues["v"] = ""
    end(runner, 2, "vert")  # plus rien à réparer : la suite
    assert first.status == "vert" and launch.launched[-1] == "acme-etl-employee"

    issues["v"] = "3 lignes non liées par un lien obligatoire"
    end(runner, 3, "vert")
    second = chain.steps[1]
    assert second.status == "en réparation" and second.soft
    assert runner.repair_ended(52, False, "non réparé, l'enchaînement continue · question : quelle clé ?", proceed=True)  # rien touché : on continue
    assert (second.status, second.repair_note) == ("vert", "non réparé, l'enchaînement continue · question : quelle clé ?")
    assert chain.running and launch.launched[-1] == "acme-etl-visit"

    end(runner, 4, "vert")
    assert runner.repair_ended(53, False, "code partagé touché, à valider avant de relancer : src/lib/steps/load.py")  # clone touché : arrêt
    assert not chain.running and chain.to_validate and chain.steps[2].status == "réparation à valider"


def test_a_green_dag_is_only_reviewed_with_the_option_and_goes_on_when_no_agent_can_start_or_after_two_tries(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "a.json", launch, repairer=lambda chain, step, watch: (1, "abc", ""))
    runner.reviewer = lambda watch: "12 lignes non liées par un lien obligatoire"
    plain = runner.start("acme", "Acme", "snap", DAGS)  # sans « Réparer seul » : le compte rendu n'est pas regardé
    end(runner, 1, "vert")
    assert plain.steps[0].status == "vert" and launch.launched == DAGS[:2]

    launch = FakeLaunch()  # aucun agent ne peut partir (clone sur une branche principale) : le DAG était vert, la chaîne continue
    runner = ChainRunner(tmp_path / "b.json", launch, repairer=lambda chain, step, watch: (None, "", "le clone est sur main"))
    runner.reviewer = lambda watch: "12 lignes non liées par un lien obligatoire"
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, "vert")
    first = chain.steps[0]
    assert (first.status, first.repairs, first.repair_note) == ("vert", 0, "pas de réparation automatique : le clone est sur main")
    assert chain.running and launch.launched == DAGS[:2]

    launch = FakeLaunch()  # deux réparations, toujours des lignes non liées : la troisième fois, on continue
    runner = ChainRunner(tmp_path / "c.json", launch, repairer=lambda chain, step, watch: (9, "abc", ""))
    runner.reviewer = lambda watch: "12 lignes non liées par un lien obligatoire"
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    for watch_id in (1, 2):
        end(runner, watch_id, "vert")
        assert runner.repair_ended(9, True, "correctif")
    end(runner, 3, "vert")
    assert chain.steps[0].status == "vert" and chain.steps[0].repairs == 2 and launch.launched == ["acme-etl-firm"] * 3 + ["acme-etl-employee"]

    def unreadable(watch):
        raise OSError("rapport illisible")
    launch = FakeLaunch()  # compte rendu illisible : un DAG vert ne s'arrête pas pour ça
    runner = ChainRunner(tmp_path / "d.json", launch, repairer=lambda chain, step, watch: (1, "abc", ""))
    runner.reviewer = unreadable
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, "vert")
    assert chain.steps[0].status == "vert" and launch.launched == DAGS[:2]


# ------------------------------------------------------------ Arrêt, reprise, redémarrage
PASSED = "⚠️ vert mais incomplet : 1 tâche(s) en échec"


def test_a_stopped_chain_waits_for_the_run_in_progress_before_going_on(tmp_path):
    """« Continuer » pendant que l'étape d'avant l'arrêt tourne encore lançait deux DAGs ensemble, puis un troisième à la fin du premier."""
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", [*DAGS, "acme-etl-site"])
    end(runner, 1, FAILED, PASSED)
    assert runner.resume(chain.id)[0]
    runner.stop(chain.id)
    assert not chain.paused and not chain.resumable  # rien à proposer tant que l'étape 2 tourne
    done, said = runner.resume(chain.id)
    assert not done and "acme-etl-employee tourne encore" in said and launch.launched == DAGS[:2]
    end(runner, 2, "vert")
    assert chain.status == "arrêtée à la main" and chain.steps[1].status == "vert" and launch.launched == DAGS[:2]  # noté, rien ne repart seul
    assert runner.resume(chain.id)[0] and launch.launched == DAGS
    end(runner, 3, "vert")
    assert launch.launched == [*DAGS, "acme-etl-site"]


def test_a_run_that_ended_while_jarvis_was_off_is_noted_on_a_stopped_chain(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch, repairer=lambda *a: pytest.fail("jamais de réparation après un arrêt"))
    runner.stop(runner.start("acme", "Acme", "snap", DAGS, repair=True).id)
    again = ChainRunner(tmp_path / "chaines.json", launch, repairer=runner.repairer)
    again.reconcile(lambda watch_id: SimpleNamespace(id=watch_id, status=FAILED, summary="Tâche load en échec.", running=False))
    step = again.get(1).steps[0]
    assert (step.status, step.message) == (FAILED, "Tâche load en échec.") and launch.launched == DAGS[:1] and again.get(1).status == "arrêtée à la main"


def test_a_step_being_launched_when_jarvis_stopped_is_never_launched_again_alone(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    runner.start("acme", "Acme", "snap", DAGS)

    def killed(*args):
        launch(*args)  # le run est parti dans Airflow, Jarvis meurt avant de le noter
        raise SystemExit
    runner.launch = killed
    with pytest.raises(SystemExit):
        end(runner, 1, "vert")
    notes = NotificationStore(tmp_path / "notifications.json")
    again = ChainRunner(tmp_path / "chaines.json", launch, notes)
    again.reconcile(lambda watch_id: SimpleNamespace(id=watch_id, status="vert", summary="", running=False))
    chain = again.get(1)
    assert launch.launched == DAGS[:2]  # pas deux fois
    assert not chain.running and chain.to_validate and [s.status for s in chain.steps] == ["vert", "lancement incertain", "non lancé"]
    assert "regarde dans Airflow" in chain.steps[1].message and "regarde dans Airflow" in notes.all()[0].detail
    assert again.rerun(1)[0] and launch.launched == [*DAGS[:2], DAGS[1]]  # c'est la personne qui relance


def test_a_chain_left_with_nothing_running_is_not_stuck_after_a_restart(tmp_path):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    chain.steps[0].status, chain.steps[0].watch_id = "en attente", None
    runner._save()
    again = ChainRunner(tmp_path / "chaines.json", launch)
    again.reconcile(lambda watch_id: None)
    assert not again.get(1).running and again.get(1).to_validate and launch.launched == DAGS[:1]


@pytest.mark.parametrize("where", ["launch", "refuse"])
def test_an_error_while_launching_stops_the_chain_and_says_why(tmp_path, where):
    launch = FakeLaunch()
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)

    def boom(*args):
        raise ValueError("configuration du client illisible")
    setattr(runner, where, boom)
    end(runner, 1, "vert")
    assert chain.status == "arrêtée à l'étape 2" and "configuration du client illisible" in chain.steps[1].message and chain.steps[2].status == "non lancé"
    assert chain.to_validate and ChainRunner(tmp_path / "chaines.json", launch).get(1).status == chain.status
    runner.launch, runner.refuse = launch, None
    assert runner.rerun(chain.id)[0] and launch.launched == DAGS[:2]


def test_a_refused_launch_can_be_tried_again(tmp_path):
    launch = FakeLaunch(refuse=DAGS[1])
    runner = ChainRunner(tmp_path / "chaines.json", launch)
    chain = runner.start("acme", "Acme", "snap", DAGS)
    end(runner, 1, "vert")
    assert chain.to_validate and chain.steps[1].message == "absent de cet Airflow"
    launch.refuse = ""
    assert runner.rerun(chain.id)[0] and launch.launched == DAGS[:2]


def test_an_agent_started_while_the_chain_was_being_stopped_stays_known(tmp_path):
    seen = []
    runner = ChainRunner(tmp_path / "chaines.json", FakeLaunch())
    runner.repairer = lambda chain, step, watch: (runner.stop(chain.id) and 9, "abc", "")
    runner.repair_started = seen.append
    chain = runner.start("acme", "Acme", "snap", DAGS, repair=True)
    end(runner, 1, FAILED)
    assert not chain.running and chain.steps[0].repair_run == 9 and chain.steps[0].repair_base == "abc" and seen == [9]


def test_a_raw_log_line_kept_by_a_broken_watch_never_reaches_the_agent():
    """Un suivi sorti en erreur garde sa dernière notification, qui cite une ligne de log : elle se lit à l'écran, pas dans un brief."""
    from jarvis import dag_report
    raw = "❌ etl-firm · load : erreur de code/données, pas de relance. Va voir : ValueError: doublon Marchand Elodie née le 12/03/1984"
    watch = SimpleNamespace(id=1, summary=raw, status="en échec ou incomplet", group="ko", clears=2, running=False)
    notes, incoherent = dag_report.notes(watch, "")
    line = dag_report.Line(SimpleNamespace(dag_id=DAGS[0], name="firm"), watch, tuple(notes), incoherent)
    text = dag_report.brief(Deployment(slug="acme", client="Acme", software="Uegar"), "snap", [line], lambda w: None)
    assert raw in line.notes and "Marchand" not in text and "12/03/1984" not in text and "Va voir" not in text
    assert DAGS[0] in text and "2 relances automatiques" in text
