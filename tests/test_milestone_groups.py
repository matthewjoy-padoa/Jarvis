"""« Lancer le jalon » depuis la vue « Groupes » : quels DAGs de groupe partent, et dans quel ordre."""
from __future__ import annotations

import re

from jarvis import dag_page, launch_checks, main, next_steps
from jarvis.sources.dags import DagChoice
from test_group_view import PAGE, client, grouped, seen  # noqa: F401


def entry(dag_id, *resources, kind="etl_group", customer="acme"):
    return dag_page.DagEntry(dag_id, customer, kind, dag_id, resources)


def order(entries, needs):
    return [e.dag_id for e in dag_page.launch_order(entries, needs)]


def test_a_group_passes_after_those_it_needs_even_through_a_resource_no_dag_treats():
    c, b, a = entry("c", "visit"), entry("b", "employee", "contract"), entry("a", "firm")
    needs = {"visit": {"absent"}, "absent": {"contract"}, "employee": {"firm"}}
    assert order([c, b, a], needs) == ["a", "b", "c"]
    assert order([c, b, a], {}) == ["c", "b", "a"]  # dépendances inconnues : l'ordre donné


def test_two_groups_that_need_each_other_start_with_the_one_that_lacks_the_least():
    # amt a besoin de deux ressources de firm, firm d'une seule d'amt ; visit dépend de firm et attend que la boucle soit passée
    visit, amt, firm = entry("visit", "visit"), entry("amt", "amt_1", "amt_2"), entry("firm", "firm_1", "firm_2")
    needs = {"amt_1": {"firm_1", "firm_2"}, "firm_1": {"amt_2"}, "visit": {"firm_2"}}
    assert order([visit, amt, firm], needs) == ["firm", "visit", "amt"]
    # la ressource manquante lancée avant, seule : plus de boucle
    assert order([visit, amt, firm, entry("etl-amt_2", "amt_2", kind="etl")], needs)[:2] == ["etl-amt_2", "firm"]


def test_the_dag_of_another_customer_or_a_group_that_comes_later_does_not_count_as_done():
    each = [entry(f"{c}-{r}", r, kind="etl", customer=c) for c in ("a", "b") for r in ("contract", "employee")]
    assert order(each, {"contract": {"employee"}}) == ["a-employee", "a-contract", "b-employee", "b-contract"]
    # employee passe deux fois, seule puis dans son groupe : contract attend les deux
    assert order([entry("own", "employee", kind="etl"), entry("contract", "contract"), entry("group", "employee", "firm")], {"contract": {"employee"}}) == ["own", "group", "contract"]


def test_a_need_that_comes_later_in_the_list_is_said_without_a_useless_button(grouped):  # noqa: F811
    first, last = entry("g1", "employee"), entry("g2", "contract")
    states = {"g1": first, "g2": last}
    note = launch_checks.check(grouped.d, [first, last], states, {"employee": {"contract"}, "contract": {"employee"}}, "snap", [], 30, by_groups=True).lines[0].notes[0]
    assert "contract, injectée plus loin" in note.text and note.fix is None


def test_groups_that_overlap_are_not_launched_twice():
    def picked(*todo):
        entries = [entry("tout", "a", "b", "c", "d"), entry("petit", "a", "b"), entry("autre", "e")]
        groups = [{"dags": [DagChoice(e.dag_id, "acme", e.kind, e.dag_id, e.resources)]} for e in entries] + [{"dags": []}]
        return [e.dag_id for e in next_steps.groups_for(list(todo), {e.dag_id: e for e in entries}, groups)]
    assert picked("a", "b") == ["petit"]  # suffit
    assert picked("a", "b", "c", "e") == ["tout", "autre"]  # « petit » est dedans
    assert picked("z") == []


def test_a_group_whose_resources_all_ended_green_on_their_own_is_already_green():
    group, a, b = entry("g", "a", "b"), entry("etl-a", "a", kind="etl"), entry("etl-b", "b", kind="etl")
    states = {e.dag_id: e for e in (group, a, b)}
    assert not launch_checks._green(group, states, None)
    a.airflow, b.airflow = seen("success", "1", 2), seen("success", "2", 1)
    assert launch_checks._green(group, states, None)
    b.airflow = seen("failed", "3", 1)
    assert not launch_checks._green(group, states, None)
    group.airflow = seen("success", "4", 3)  # vert, mais b a échoué depuis, relancée seule
    assert not launch_checks._green(group, states, None)
    group.airflow = seen("success", "5", .5)
    assert launch_checks._green(group, states, None)


def dags(html):
    return re.findall(r'name="dag_id" value="([^"]+)"', html)


def test_the_milestone_launches_what_the_view_shows(grouped):  # noqa: F811
    link = lambda view: re.search(r'href="([^"]+/carte/lancer-jalon/1[^"]*)"', grouped.get(f"{PAGE}?jalon=1&injections={view}").text)[1].replace("&amp;", "&")
    assert link("groupes").endswith("&injections=groupes") and link("ressources").endswith("&injections=ressources")
    card = grouped.get(link("groupes"), headers={"HX-Request": "true"}).text
    assert re.findall(r"<code>([^<]+)</code>", card) == ["etl-group-administratif"] and "par groupes" in card
    checks = re.search(r'hx-get="([^"]+/verifications[^"]+)"', card)[1].replace("&amp;", "&")
    html = grouped.get(checks).text
    assert dags(html) == ["etl-group-administratif"] and "injecte aussi zone, center" in html
    assert "injections=groupes" in re.search(r'hx-get="([^"]+)"[^>]*>Revérifier', html)[1]  # la relecture garde le choix
    assert "etl-group" not in grouped.get(link("ressources"), headers={"HX-Request": "true"}).text
    # un groupe sans DAG à lui : les DAGs de ses ressources ne partent pas à sa place
    assert dags(grouped.get(f"{PAGE}/jalon/2/verifications?stack=snap&injections=groupes").text) == []
    assert dags(grouped.get(f"{PAGE}/jalon/2/verifications?stack=snap&injections=ressources").text) == ["etl-employee", "etl-contract"]
    grouped.cookies.set(main.VIEWS_COOKIE, "cockpit.injections:groupes")  # lien sans choix : la vue gardée
    assert dags(grouped.get(f"{PAGE}/jalon/1/verifications?stack=snap").text) == ["etl-group-administratif"]


def test_a_need_that_only_a_group_treats_offers_that_group_and_only_there(grouped):  # noqa: F811
    d = grouped.d
    d.actions[2].resources, d.actions[3].milestone = ["planning_item"], d.actions[1].milestone  # contract, à faire dans le jalon 1
    group, own = entry("etl-group-base", "employee", "contract"), entry("etl-visit", "visit", kind="etl")
    notes = lambda by_groups: launch_checks.check(d, [own], {e.dag_id: e for e in (group, own)}, {"visit": {"contract"}}, "snap", [], 30, by_groups=by_groups).lines[0].notes
    assert notes(True)[0].fix.value == ("etl-group-base",) and notes(True)[0].fix.kind == launch_checks.ADD
    group.resources = ("employee",)  # aucun groupe ne l'injecte : dit, sans proposer un DAG de ressource
    assert "qu'aucun DAG de groupe n'injecte" in notes(True)[0].text and notes(True)[0].fix is None
    assert notes(False)[0].fix.kind == launch_checks.CREATE  # vue « Ressources » : jamais un groupe
