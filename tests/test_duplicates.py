"""Doublons possibles parmi les retours de recette ouverts (duplicates.py) et leur bloc sur l'onglet Recette d'une fiche.
Tous les retours sont fictifs."""

import dataclasses

import pytest
from fastapi.testclient import TestClient

from deploy_hub import duplicates, main
from deploy_hub.duplicates import possible_duplicates
from deploy_hub.models import RetourRecette

SLUG = "client-demo"
RECETTE = f"/deploiements/{SLUG}/recette"
DONE = "INTE - Vérifié en INTEGRATION"


def retour(id: str, ligne: str = "", commentaire: str = "", data_type: str = "Visites historiques", **fields) -> RetourRecette:
    return RetourRecette(id, data_type=data_type, ligne=ligne, commentaire_client=commentaire, **fields)


# Deux formulations du même problème (3 mots utiles sur 5 en commun), puis un autre problème du même type de données.
MISSING_1 = retour("R-10", "Conclusion des visites de reprise", "La conclusion est absente sur les visites de reprise.")
MISSING_2 = retour("R-11", "Visites de reprise sans conclusion", "Il manque la conclusion des visites de reprise",
                   status="INTE - En cours")
OTHER = retour("R-12", "Médecin de la visite", "Le nom du médecin est erroné sur les visites périodiques.")


def ids(groups) -> list[list[str]]:
    return [[r.id for r in g.retours] for g in groups]


@pytest.fixture
def fiche(monkeypatch):
    """La fiche de démo avec d'autres retours : fiche(retours) la sert à l'app."""
    def serve(retours):
        d = dataclasses.replace(main.fiches.get_deployment(SLUG), retours=list(retours))
        monkeypatch.setattr(main.fiches, "get_deployment", lambda slug: d if slug == SLUG else None)
    return serve


def test_close_texts_of_the_same_data_type_are_grouped():
    (group,) = possible_duplicates([MISSING_1, OTHER, MISSING_2])
    assert [r.id for r in group.retours] == ["R-10", "R-11"]  # l'ordre de la fiche
    assert group.percent == 60 and group.data_type == "Visites historiques"
    assert group.words == ("conclusion", "visites", "reprise")  # tels qu'écrits dans le premier retour
    assert group.score >= duplicates.SIMILARITY_THRESHOLD


def test_accents_case_and_plurals_do_not_hide_a_duplicate():
    a = retour("R-1", commentaire="Examens complémentaires repris en double")
    b = retour("R-2", commentaire="EXAMEN COMPLEMENTAIRE REPRIS EN DOUBLE")
    assert ids(possible_duplicates([a, b])) == [["R-1", "R-2"]]
    assert possible_duplicates([a, b])[0].percent == 100


def test_the_same_line_of_the_workbook_is_not_a_duplicate_without_a_comment():
    """Le titre est la ligne du cahier de recette : des retours distincts la partagent mot pour mot. Sans commentaire du
    client qui se ressemble, ils ne sont pas rapprochés."""
    line = "Conclusion des visites de reprise"
    assert possible_duplicates([retour("R-1", line), retour("R-2", line)]) == []
    assert possible_duplicates([retour("R-1", line, "Elle manque sur les visites de 2019."), retour("R-2", line)]) == []
    apart = [retour("R-1", line, "Le médecin affiché n'est pas le bon."), retour("R-2", line, "La date est décalée d'un jour.")]
    assert possible_duplicates(apart) == []


def test_different_data_types_are_never_grouped():
    same_text = dataclasses.replace(MISSING_2, data_type="Vaccins")
    assert possible_duplicates([MISSING_1, same_text]) == []
    same_type = dataclasses.replace(MISSING_2, data_type="visites historiques ")  # casse et espaces près
    assert ids(possible_duplicates([MISSING_1, same_type])) == [["R-10", "R-11"]]


def test_different_softwares_are_never_grouped_when_both_are_known():
    a, b = dataclasses.replace(MISSING_1, software="Logiciel A"), dataclasses.replace(MISSING_2, software="Logiciel B")
    assert possible_duplicates([a, b]) == []
    assert ids(possible_duplicates([a, MISSING_2])) == [["R-10", "R-11"]]  # logiciel non précisé d'un côté : comparés
    assert ids(possible_duplicates([a, dataclasses.replace(b, software="logiciel a")])) == [["R-10", "R-11"]]


def test_closed_retours_are_ignored():
    assert possible_duplicates([MISSING_1, dataclasses.replace(MISSING_2, status=DONE)]) == []


def test_retours_without_usable_text_are_never_grouped():
    empty = [retour("R-1"), retour("R-2")]
    short = [retour("R-3", "Visites KO"), retour("R-4", "Visites KO")]  # moins de MIN_WORDS mots utiles
    hollow = [retour("R-5", "Il n'y a pas de 12/03/2021"), retour("R-6", "Il n'y a pas de 12/03/2021")]  # mots vides et nombres
    assert possible_duplicates(empty + short + hollow) == []
    # L'exemple et le suivi ne comptent pas : seuls le titre et le commentaire du client décrivent le problème.
    followed = [retour(f"R-{n}", analyse="Filtre trop strict sur les visites de reprise", exemple="Salarié fictif numéro un")
                for n in (7, 8)]
    assert possible_duplicates(followed) == []


def test_a_retour_joins_a_group_only_if_it_looks_like_every_member():
    a = retour("R-1", commentaire="alpha bravo charlie delta")
    b = retour("R-2", commentaire="alpha bravo charlie delta echo foxtrot")  # proche de a (4/6) et de c (4/6)
    c = retour("R-3", commentaire="charlie delta echo foxtrot")  # loin de a (2/6)
    groups = possible_duplicates([a, b, c])
    assert ids(groups) == [["R-1", "R-2"]]  # à ressemblance égale, la première paire de la fiche ; R-3 ne s'y accroche pas
    trio = possible_duplicates([a, b, retour("R-4", commentaire="alpha bravo charlie delta echo")])
    assert ids(trio) == [["R-1", "R-2", "R-4"]] and trio[0].percent == 67  # la plus faible des trois ressemblances


def test_groups_are_sorted_surest_first_and_the_order_is_stable():
    exact = [retour("V-1", commentaire="Vaccin sans date d'injection", data_type="Vaccins"),
             retour("V-2", commentaire="Vaccin sans date d'injection", data_type="Vaccins")]
    retours = [MISSING_1, OTHER, exact[0], MISSING_2, exact[1]]
    groups = possible_duplicates(retours)
    assert ids(groups) == [["V-1", "V-2"], ["R-10", "R-11"]] and [g.percent for g in groups] == [100, 60]
    assert possible_duplicates(retours) == groups  # même entrée, même résultat
    assert ids(possible_duplicates(reversed(retours))) == [["V-2", "V-1"], ["R-11", "R-10"]]  # chaque groupe suit l'ordre reçu
    # À ressemblance égale : le groupe le plus gros d'abord, puis l'ordre de la fiche.
    twins = [retour(f"A-{n}", commentaire="Adhérent radié repris actif", data_type="Adhérents") for n in (1, 2, 3)]
    assert ids(possible_duplicates([exact[0], twins[0], exact[1], twins[1], twins[2]])) == [["A-1", "A-2", "A-3"], ["V-1", "V-2"]]


def test_only_the_first_common_words_are_shown():
    long = "alpha bravo charlie delta echo foxtrot golf hotel"
    (group,) = possible_duplicates([retour("R-1", commentaire=long), retour("R-2", commentaire=long)])
    assert len(group.words) == 8 and group.words_text == "alpha, bravo, charlie, delta, echo, foxtrot…"


def test_a_few_hundred_open_retours_of_one_type_stay_cheap():
    """Pire cas : un seul type de données. Chaque retour a ses propres mots, sauf deux."""
    retours = [retour(f"R-{n}", commentaire=f"mot{n}a mot{n}b mot{n}c visite reprise") for n in range(300)]
    retours += [dataclasses.replace(MISSING_1), dataclasses.replace(MISSING_2)]
    assert ids(possible_duplicates(retours)) == [["R-10", "R-11"]]


def test_recette_tab_has_no_duplicates_block_when_nothing_looks_alike():
    html = TestClient(main.app).get(RECETTE).text  # fiche de démo : un retour ouvert par type de données
    assert "Statut des retours" in html and "Doublons possibles" not in html


def test_recette_tab_lists_possible_duplicates_without_deciding(fiche):
    fiche([dataclasses.replace(MISSING_1, notion_url="https://example.com/r-10"), MISSING_2, OTHER])
    client = TestClient(main.app)
    for vue in ("", "?vue=kanban"):
        html = client.get(RECETTE + vue).text
        assert "Doublons possibles" in html and "1 groupe(s) à vérifier" in html
        block = html.split("Doublons possibles")[1].split("</details>")[0]
        assert "60 % de mots communs : conclusion, visites, reprise" in block and "<strong>Visites historiques</strong>" in block
        assert "Ce ne sont que des propositions" in block and "Jarvis ne modifie rien" in block
        for r in (MISSING_1, MISSING_2):
            assert f"<code>{r.id}</code>" in block and f'href="/deploiements/{SLUG}/ticket/retour/{r.id}"' in block
            assert r.ligne in block and f'<span class="badge g-{r.group}">{r.status}</span>' in block
        assert 'href="https://example.com/r-10"' in block and "R-12" not in block
        assert "<form" not in block and "<button" not in block  # rien à lancer : Jarvis propose seulement


def test_recette_tab_hides_the_block_once_the_duplicate_is_closed(fiche):
    fiche([MISSING_1, dataclasses.replace(MISSING_2, status=DONE), OTHER])
    assert "Doublons possibles" not in TestClient(main.app).get(RECETTE + "?tous=true").text


def test_all_clients_page_does_not_look_for_duplicates(fiche, monkeypatch):
    fiche([MISSING_1, MISSING_2])
    d = main.fiches.get_deployment(SLUG)
    monkeypatch.setattr(main, "_deployments", lambda request: [d])
    html = TestClient(main.app).get("/recette").text
    assert "Visites de reprise sans conclusion" in html and "Doublons possibles" not in html
