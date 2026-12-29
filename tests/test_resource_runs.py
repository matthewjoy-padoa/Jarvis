"""Vue « Ressources » de la colonne « Injections » : chaque ressource suit le résultat du DAG de son groupe, quel que soit son jalon."""

import re
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from test_group_view import OK, grouped, seen, tasks  # noqa: F401 : grouped est une fixture
from test_next_steps import PAGE, client, injection, J1, J2  # noqa: F401 : client est une fixture

from jarvis import launch_checks, main
from jarvis.dag_page import DagEntry
from jarvis.models import ResourceInjection
from jarvis.resource_runs import Outcome
from jarvis.sources.dag_chain import DagChain, Step
from jarvis.sources.dag_watch import RUN_STOPPED, DagWatch
from jarvis.sources.dags import DagChoice

J6 = "Jalon 6 : Notes"
GROUP = "etl-group-administratif"
KO = ["success", "failed", "upstream_failed", "upstream_failed"]


def lines(html: str, folded: bool = False) -> dict[str, tuple[str, str]]:
    """{ressource: (couleur, texte)} de la vue « Ressources » ; folded : celles que replie « déjà passés »."""
    html = html.split('id="ck-next-injections"', 1)[-1].split('id="ck-running"', 1)[0]
    top, _, rest = html.partition('data-keep-open="a-faire-passes"')
    rest, _, after = rest.partition("</details>")
    found = {}
    for color, body in re.findall(r'<span class="ck-dot key g-(\w+)"[^>]*></span>\s*<span class="ck-row-text">(.*?</small>)</span>', rest if folded else top + after, re.S):
        title, small = re.search(r">([^<]+)</a><small>(.*)</small>", body, re.S).groups()
        assert title not in found, f"deux lignes pour {title}"
        found[title] = (color, re.sub(r"<[^>]+>", "", small).replace("&#39;", "'"))
    return found


def buttons(html: str, resource: str) -> list[str]:
    return re.findall(rf'aria-label="([^":]+) : {resource}"', html)


def watch(i: int, dag_id: str, status: str, hours: float, **more) -> DagWatch:
    return DagWatch(id=i, slug="acme", client="Acme", customer="acme", dag_id=dag_id, run_id=f"r{i}", padoa_env="snap", card="",
                    started_at=datetime.now() - timedelta(hours=hours), status=status, **more)


@pytest.fixture
def several(grouped, monkeypatch):  # noqa: F811
    """Le groupe administratif réunit une ressource du jalon 1 (location), une du jalon 2 (center) et une du jalon 6 (zone) ;
    location et zone ont aussi leur propre DAG."""
    c = grouped
    c.d.actions = [injection(1, "location", J1), injection(2, "center", J2), injection(3, "zone", J6)]
    before = main.dag_catalogue.dags_for
    own = [DagChoice(f"etl-{r}", "acme", "etl", "", (r,)) for r in ("location", "zone")]
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: before(customers, resources) + [
        x for x in own if resources is None or set(x.resources) & set(resources)])
    monkeypatch.setattr(main.dag_watch, "report", lambda w: "")
    return c


def test_a_group_updates_its_resources_in_every_milestone(several):
    several.runs = {GROUP: seen("failed", "g", 1)}
    several.tasks = tasks(location=OK, center=KO, zone=OK)
    first, second, sixth = (several.get(f"{PAGE}?jalon={n}").text for n in (1, 2, 6))
    assert lines(first)["location"][0] == "in_progress" and "vert · groupe administratif · snap · Jalon 1" in lines(first)["location"][1]
    assert lines(second)["center"][0] == "ko" and "en échec : clean · groupe administratif · snap" in lines(second)["center"][1]
    assert "vert · groupe administratif · snap · Jalon 6" in lines(sixth)["zone"][1] and "pas encore terminé dans Notion" in lines(sixth)["zone"][1]
    # d'un autre jalon : repliées en bas, à jour aussi
    assert {r: c for r, (c, _) in lines(first, folded=True).items()} == {"center": "ko", "zone": "done"}
    everything = lines(several.get(f"{PAGE}?jalon=toutes").text)
    assert {r: everything[r][0] for r in ("location", "center", "zone")} == {"location": "in_progress", "center": "ko", "zone": "in_progress"}
    assert buttons(first, "location") == ["Lancer"] and 'value="etl-location"' in first and GROUP not in first  # son bouton ne lance que son DAG
    assert "Lancer" not in buttons(second, "center")


def test_the_latest_run_wins_whichever_dag_it_comes_from(several):
    several.runs = {GROUP: seen("success", "g", 1), "etl-location": seen("failed", "l", 5), "etl-zone": seen("failed", "z", .5)}
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    found = lines(several.get(f"{PAGE}?jalon=toutes").text)
    assert "vert · groupe administratif" in found["location"][1]  # son échec est d'avant
    assert found["zone"][0] == "ko" and "groupe" not in found["zone"][1]  # relancée seule depuis, en échec
    several.runs[GROUP] = seen("success", "g", 1, env="recette")  # vert ailleurs : rien n'est dit de snap
    assert lines(several.get(f"{PAGE}?jalon=toutes").text)["location"][0] == "ko"


def test_an_old_failure_followed_here_is_replaced_by_the_group(several):
    main.dag_watch.watches[:] = [watch(2, GROUP, "vert", 1), watch(1, "etl-location", "en échec ou incomplet", 5)]
    several.runs = {GROUP: seen("success", "r2", 1), "etl-location": seen("failed", "r1", 5)}
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    page = several.get(f"{PAGE}?jalon=1").text
    assert lines(page)["location"][0] == "in_progress" and "En échec" not in lines(page)["location"][1]
    main.dag_chains.chains.append(DagChain(4, "acme", "Acme", "snap", [Step("etl-location", "en échec", 1)], datetime.now() - timedelta(hours=5),
                                           status="arrêtée", ended_at=datetime.now() - timedelta(hours=4)))
    assert "vert · groupe administratif" in lines(several.get(f"{PAGE}?jalon=1").text)["location"][1]  # l'enchaînement arrêté avant lui non plus


def test_a_running_group_moves_each_resource_on_its_own(several):
    main.dag_watch.watches[:] = [watch(3, GROUP, "suivi en cours", .1)]
    several.runs = {GROUP: seen("running", "r3", .1)}
    several.tasks = tasks(zone=OK, center=["success", "running", None, None], location=[None] * 4)
    page = several.get(f"{PAGE}?jalon=toutes").text
    found = lines(page)
    assert found["zone"][0] == "done" and "vert · groupe administratif, encore en cours" in found["zone"][1]
    assert found["center"][0] == "in_progress" and "en cours : clean · 1/4 tâches · groupe administratif" in found["center"][1]
    assert found["location"][0] == "todo" and "en attente · groupe administratif" in found["location"][1]
    assert [buttons(page, r) for r in ("center", "zone", "location")] == [["En cours"], ["Suivre"], ["Suivre"]]  # aucune ne se relance pendant ce temps
    several.tasks = None  # Airflow ne donne pas les tâches : la ligne dit au moins que le groupe tourne
    assert "en cours sur snap" in lines(several.get(f"{PAGE}?jalon=1").text)["location"][1]


def test_a_group_just_launched_does_not_show_its_previous_result(several):
    main.dag_watch.watches[:] = [watch(4, GROUP, "suivi en cours", 0), watch(3, GROUP, "vert", 5)]
    several.runs = {GROUP: seen("success", "r3", 5)}  # le relevé d'Airflow a quelques secondes de retard
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    assert "en cours sur snap" in lines(several.get(f"{PAGE}?jalon=1").text)["location"][1]


def test_a_skipped_resource_keeps_its_previous_result(several):
    several.runs = {GROUP: seen("success", "g", 1), "etl-location": seen("failed", "l", 5)}
    several.tasks = tasks(location=["skipped"] * 4, center=["skipped"] * 4, zone=OK)
    found = lines(several.get(f"{PAGE}?jalon=toutes").text)
    assert found["location"][0] == "ko" and "groupe" not in found["location"][1]
    assert "vert" not in found["center"][1] and "seulement celui du groupe administratif" in found["center"][1]


def test_without_its_tasks_only_the_group_is_said_to_have_failed(several):
    several.runs, several.tasks = {GROUP: seen("failed", "g", 1)}, None
    assert "groupe administratif : en échec · snap" in lines(several.get(f"{PAGE}?jalon=1").text)["location"][1]
    several.runs = {GROUP: seen("success", "g", 1)}
    assert "vert · groupe administratif" in lines(several.get(f"{PAGE}?jalon=1").text)["location"][1]


def test_a_failure_in_the_group_is_shown_even_once_done_in_notion(several):
    several.d.actions = [replace(a, status="Terminé") if a.resources == ["center"] else a for a in several.d.actions] + [injection(4, "sector", J2)]
    several.runs = {GROUP: seen("failed", "g", 1)}
    several.tasks = tasks(location=OK, center=KO, zone=OK)
    assert lines(several.get(f"{PAGE}?jalon=2").text)["center"][0] == "ko"


def test_green_with_unlinked_lines_says_so_for_that_resource_only(several, monkeypatch):
    main.dag_watch.watches[:] = [watch(5, GROUP, "vert", 1)]
    several.runs, several.tasks = {GROUP: seen("success", "r5", 1)}, tasks(location=OK, center=OK, zone=OK)
    table = ("### Compare and identify\n| resource | in flow only | flow ≠ db | not linked mandatory | not linked optional |\n|---|---:|---:|---:|---:|\n"
             "| location | 1 | 2 | 1 204 | 0 |\n| zone | 1 | 2 | 0 | 0 |\n")
    monkeypatch.setattr(main.dag_watch, "report", lambda w: table)
    found = lines(several.get(f"{PAGE}?jalon=toutes").text)
    assert "1204 lignes non liées (lien obligatoire)" in found["location"][1] and "non liée" not in found["zone"][1]


def test_a_group_whose_dag_left_the_branch_still_counts(several, monkeypatch):
    """Lancé depuis une branche, puis le clone est passé sur une autre qui n'a pas ce DAG."""
    left = main.dag_catalogue.dags_for
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [x for x in left(customers, resources) if not x.groupe])
    main.dag_watch.watches[:] = [watch(6, "acme-etl_group-administratif", "vert", 1)]
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    column = several.get(f"{PAGE}/a-faire/injections?jalon=2").text
    assert "vert · groupe administratif" in lines(column)["center"][1] and "acme-etl_group-administratif" not in column  # il ne se lance plus
    main.dag_watch.watches[0].status = "suivi en cours"
    several.tasks = tasks(location=OK, center=["running", None, None, None], zone=OK)
    assert "en cours : transform" in lines(several.get(f"{PAGE}?jalon=2").text)["center"][1]


def test_the_groups_are_read_once_and_only_when_needed(several):
    several.runs = {GROUP: seen("success", "g", 1), "etl-location": seen("success", "l", .5), "etl-zone": seen("success", "z", .5)}
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    several.get(f"{PAGE}/a-faire/injections?jalon=toutes")
    assert several.read == [(GROUP, "g", True)]  # pour center ; une seule lecture pour ses trois ressources
    several.read.clear()
    several.get(f"{PAGE}/a-faire/injections?jalon=toutes&injections=groupes")
    assert not several.read  # la vue « Groupes » ne lit que les groupes dépliés


def test_a_resource_launched_alone_after_its_group_is_not_said_green(several, monkeypatch):
    """Les deux DAGs ont quitté la branche ; le sien a échoué après le groupe."""
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [])
    main.dag_watch.watches[:] = [watch(8, "acme-etl-center", "en échec ou incomplet", 1), watch(7, "acme-etl_group-administratif", "vert", 2)]
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    found = lines(several.get(f"{PAGE}/a-faire/injections?jalon=toutes").text)
    assert "vert" not in found["center"][1] and "vert · groupe administratif" in found["location"][1]


def test_the_group_of_one_customer_does_not_hide_the_failure_of_another(several, monkeypatch):
    before = main.dag_catalogue.dags_for
    other = DagChoice("b-etl-location", "b", "etl", "", ("location",))
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [
        *before(customers, resources), *([other] if resources is None or "location" in resources else [])])
    several.runs = {GROUP: seen("success", "g", 1), "b-etl-location": seen("failed", "b", 5)}
    several.tasks = tasks(location=OK, center=OK, zone=OK)
    column = several.get(f"{PAGE}/a-faire/injections?jalon=1").text
    assert "En échec · snap" in column and "vert · groupe administratif" in column  # les deux se voient


def test_without_injection_cards_a_resource_to_do_stays_in_the_list(several):
    several.d.actions, several.d.resources = [], [ResourceInjection(name="center", status="")]
    several.runs, several.tasks = {GROUP: seen("success", "g", 1)}, tasks(location=OK, center=OK, zone=OK)
    assert "vert · groupe administratif" in lines(several.get(f"{PAGE}/a-faire/injections").text)["center"][1]


def test_a_stopped_group_does_not_call_an_unfinished_resource_green(several):
    main.dag_watch.watches[:] = [watch(9, GROUP, RUN_STOPPED, 1)]
    several.runs = {GROUP: seen("failed", "r9", 1)}
    several.tasks = tasks(location=OK, center=["success", "skipped", "skipped", "skipped"], zone=["failed", "skipped", "skipped", "skipped"])  # ce que fait Airflow d'un run arrêté
    found = lines(several.get(f"{PAGE}/a-faire/injections?jalon=toutes").text)
    assert "groupe arrêté, peut-être pas finie" in found["center"][1] and "vert ·" in found["location"][1] and found["zone"][0] == "ko"


def plan(html: str) -> dict[str, tuple[str, bool, str]]:
    """{DAG: (verdict, coché, remarques)} de « Lancer le jalon »."""
    found = {}
    for item in html.split('<input type="checkbox" name="dag_id" value="')[1:]:
        body = item.split("</li>\n      ")[0]
        found[item.split('"')[0]] = (re.search(r'<span class="badge[^>]*>([^<]+)', item)[1], " checked" in item.split(">")[0], re.sub(r"<[^>]+>", " ", body).replace("&#39;", "'"))
    return found


def checks(c, view: str = "ressources") -> dict:
    return plan(c.get(f"{PAGE}/jalon/1/verifications?stack=snap&injections={view}").text)


@pytest.fixture
def both(several):
    """location et zone dans le même jalon, avec chacune son DAG."""
    several.d.actions = [injection(1, "location", J1), injection(3, "zone", J1)]
    return several


def test_the_milestone_leaves_out_what_the_group_made_green(both):
    both.runs = {GROUP: seen("failed", "g", 1), "etl-location": seen("failed", "l", 5), "etl-zone": seen("success", "z", 5)}
    both.tasks = tasks(location=OK, center=OK, zone=KO)
    found = checks(both)
    assert found["etl-location"][:2] == ("Déjà vert", False) and "par le groupe administratif : vert" in found["etl-location"][2]
    assert "dernier run en échec" not in found["etl-location"][2]  # son vieil échec ne vaut plus
    assert found["etl-zone"][:2] == ("Prêt", True) and "par le groupe administratif : en échec : clean" in found["etl-zone"][2]
    both.runs["etl-location"] = seen("failed", "l2", .5)  # relancée seule depuis
    assert checks(both)["etl-location"][:2] == ("Prêt", True)


def test_the_milestone_does_not_relaunch_what_a_running_group_is_doing(both):
    both.runs = {GROUP: seen("running", "g", .1), "etl-location": seen("success", "l", 5), "etl-zone": seen("failed", "z", 5)}
    both.tasks = tasks(location=OK, center=[None] * 4, zone=["success", "running", None, None])
    found = checks(both)
    assert found["etl-zone"][:2] == ("En cours", False) and "s'en occupe en ce moment" in found["etl-zone"][2]
    assert found["etl-location"][:2] == ("Déjà vert", False)  # rien n'est coché tant que le groupe tourne
    both.tasks = tasks(location=OK, center=OK, zone=KO[:1] + ["failed", None, None])
    assert checks(both)["etl-zone"][:2] == ("Prêt", True)  # déjà en échec dans le groupe : à relancer après lui


def test_the_milestone_ignores_a_failed_group_without_its_tasks(both):
    both.runs = {GROUP: seen("failed", "g", 1), "etl-location": seen("success", "l", 5)}
    both.tasks = None
    assert checks(both)["etl-location"][:2] == ("Déjà vert", False) and checks(both)["etl-zone"][:2] == ("Prêt", True)


def test_a_need_made_green_by_its_group_is_not_missing(both):
    needs, d = {"zone": {"location"}}, both.d
    d.actions[0].milestone = "Jalon 0 : Avant"
    own, group = DagEntry("etl-zone", "acme", "etl", "zone", ("zone",)), DagEntry(GROUP, "acme", "etl_group", "groupe administratif", ("location", "zone"), airflow=seen("failed", "g", 1))
    notes = lambda state: [n.text for n in launch_checks.check(d, [own], {e.dag_id: e for e in (own, group)}, needs, "snap", [], 30, outcomes={("acme", "location"): Outcome(group, state, "")}).lines[0].notes]
    assert notes("ok") == [] and "il lui faut location" in notes("ko")[0]


def test_the_milestone_does_not_wait_for_a_group_that_skipped_the_resource(both):
    both.runs = {GROUP: seen("running", "g", .1), "etl-zone": seen("failed", "z", 5)}
    both.tasks = tasks(location=[None] * 4, center=OK, zone=["skipped"] * 4)
    found = checks(both)
    assert found["etl-zone"][:2] == ("Prêt", True) and found["etl-location"][:2] == ("En cours", False)
    both.tasks = None  # tout juste lancé, ses tâches ne sont pas lues : il s'occupe de tout
    assert {k: x[:2] for k, x in checks(both).items()} == {"etl-zone": ("En cours", False), "etl-location": ("En cours", False)}


def test_a_running_group_that_left_the_branch_is_still_waited_for(both, monkeypatch):
    before = main.dag_catalogue.dags_for
    monkeypatch.setattr(main.dag_catalogue, "all_groups", lambda customers, path=None: [
        {"groupe": "administratif", "customer": "acme", "resources": ["location", "center", "zone"], "dags": []}])
    monkeypatch.setattr(main.dag_catalogue, "dags_for", lambda customers, resources=None, path=None: [x for x in before(customers, resources) if x.dag_id != GROUP])
    main.dag_watch.watches[:] = [watch(9, "acme-etl_group-administratif", "suivi en cours", .1)]
    both.runs, both.tasks = {}, tasks(location=OK, center=OK, zone=["success", "running", None, None])
    found = checks(both)
    assert found["etl-zone"][:2] == ("En cours", False) and found["etl-location"][:2] == ("Déjà vert", False)
    steps = main._with_waits(both.d, "snap", ["etl-zone"])
    assert [(s.dag_id, s.adopted) for s in steps] == [("acme-etl_group-administratif", True), ("etl-zone", False)]
