"""Lien avec InteCG (jeu de cartes de l'équipe) : un DAG ou un agent lancé a une chance de rapporter un booster, que
Jarvis garde et que son lien porte au jeu. Aucun appel réseau, aucune commande lancée."""

import json
import os
import re
import socket
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from deploy_hub import main
from deploy_hub.sources import intecg
from deploy_hub.sources.notifications import NotificationStore

GAME = "http://localhost:5173"
WHEN = datetime(2026, 11, 27, 10, 30)
KEY = r"[A-Za-z0-9][A-Za-z0-9:._-]{0,59}"  # forme acceptée par InteCG (server/dbPlugin.ts, JARVIS_KEY_RE)


def keys_of(link: str) -> list[str]:
    assert link.startswith(GAME + "/?jarvis=")
    return link.removeprefix(GAME + "/?jarvis=").split(",")


@pytest.fixture
def sure(monkeypatch, tmp_path):
    """InteCG relié, tirage toujours gagnant, boosters de l'app gardés dans un dossier du test."""
    monkeypatch.setenv("INTECG_URL", GAME + "/")
    monkeypatch.setattr(main.boosters, "chance", 1)
    monkeypatch.setattr(main.boosters, "_path", tmp_path / "intecg-boosters.json")
    main.notifications.path.unlink(missing_ok=True)
    yield main.boosters
    main.notifications.path.unlink(missing_ok=True)


def test_tirage_identique_a_celui_du_jeu():
    # Valeur vérifiée par le test du jeu (intecg : server/dbPlugin.test.ts, jarvisRoll) : même clé, même tirage.
    assert intecg.roll("dag:12:20261127103000:a3f9c2e1") == pytest.approx(0.7142938, abs=1e-6)
    rolls = [intecg.roll(f"dag:{i}:20261127103000") for i in range(5000)]
    assert all(0 <= r < 1 for r in rolls) and abs(sum(r < intecg.CHANCE for r in rolls) / 5000 - intecg.CHANCE) < 0.02


def test_adresse_du_jeu_par_defaut_sur_le_poste_et_coupure(monkeypatch, tmp_path):
    monkeypatch.setenv("INTECG_DIR", str(tmp_path))  # pas de dépôt du jeu sur la machine : le lien existe quand même
    monkeypatch.setenv("INTECG_URL", "")
    assert intecg.folder() is None and intecg.url() == intecg.DEFAULT_URL
    monkeypatch.setenv("INTECG_URL", "http://vm:5174/")
    assert intecg.url() == "http://vm:5174" and intecg._address() == ("vm", 5174)
    for value in ("aucun", "localhost:5173", "javascript:alert(1)"):
        monkeypatch.setenv("INTECG_URL", value)
        boosters = intecg.Boosters(path=tmp_path / "b.json", chance=1)
        assert intecg.url() == "" and not boosters.earned("dag", 1, WHEN, "DAG lancé") and boosters.claim_url() == ""
    assert not (tmp_path / "b.json").exists()


def test_booster_gagne_garde_annonce_et_porte_au_jeu_par_le_lien(monkeypatch, tmp_path):
    monkeypatch.setenv("INTECG_URL", GAME)
    monkeypatch.setattr(intecg, "DAILY_MAX", 5)  # trois gains le même jour, pour suivre une clé gagnée après un clic
    notes = NotificationStore(tmp_path / "notifications.json")
    boosters = intecg.Boosters(notes, tmp_path / "b.json", chance=1)
    assert boosters.claim_url() == GAME and boosters.waiting() == 0  # rien gagné : le lien ouvre le jeu, sans clé
    assert boosters.earned("dag", 1, WHEN, "DAG lancé", "Client Démo") and boosters.earned("agent", 7, WHEN, "Agent lancé")
    [agent, dag] = notes.all()
    assert (dag.kind, dag.title, dag.client) == ("dag", "InteCG · booster gagné (DAG lancé)", "Client Démo")
    assert agent.title == "InteCG · booster gagné (Agent lancé)" and boosters.waiting() == 2
    first, second = keys_of(boosters.claim_url())
    assert re.fullmatch(r"dag:1:20261127103000:[0-9a-f]{8}", first) and re.fullmatch(r"agent:7:20261127103000:[0-9a-f]{8}", second)
    assert all(re.fullmatch(KEY, key) for key in (first, second)) and dag.key == f"intecg:{first}"
    # Portés au jeu : plus rien n'attend, mais les clés repartent à chaque clic (le jeu ignore celles déjà comptées).
    assert boosters.waiting() == 0 and keys_of(boosters.claim_url()) == [first, second]
    assert boosters.earned("dag", 2, WHEN, "DAG lancé") and boosters.waiting() == 1 and len(keys_of(boosters.claim_url())) == 3


def test_tirage_perdu_maximum_du_jour_et_oubli_apres_une_semaine(monkeypatch, tmp_path):
    monkeypatch.setenv("INTECG_URL", GAME)
    notes, path = NotificationStore(tmp_path / "notifications.json"), tmp_path / "b.json"
    assert not intecg.Boosters(notes, path, chance=0).earned("dag", 1, WHEN, "DAG lancé") and not path.exists() and notes.all() == []
    boosters = intecg.Boosters(notes, path, chance=1)
    assert [boosters.earned("dag", i, WHEN, "DAG lancé") for i in range(intecg.DAILY_MAX + 2)] == [True] * intecg.DAILY_MAX + [False] * 2
    assert boosters.waiting() == intecg.DAILY_MAX == len(notes.all())
    # Hier : ne compte plus dans le maximum du jour, mais reste à porter. Il y a huit jours : oublié.
    items = json.loads(path.read_text())
    items[0]["won"] = (datetime.now() - timedelta(days=1)).isoformat()
    items[1]["won"] = (datetime.now() - timedelta(days=intecg.KEPT_DAYS + 1)).isoformat()
    path.write_text(json.dumps(items))
    assert boosters.waiting() == intecg.DAILY_MAX - 1 and boosters.earned("dag", 99, WHEN, "DAG lancé")
    assert items[1]["key"] not in keys_of(boosters.claim_url()) and items[0]["key"] in keys_of(boosters.claim_url())


def test_fichier_illisible_ou_dossier_absent_ne_casse_rien(monkeypatch, tmp_path):
    monkeypatch.setenv("INTECG_URL", GAME)
    path = tmp_path / "pas" / "encore" / "b.json"
    boosters = intecg.Boosters(path=path, chance=1)
    assert boosters.earned("dag", 1, WHEN, "DAG lancé") and boosters.waiting() == 1  # dossier créé au besoin
    path.write_text("{pas du json")
    assert boosters.waiting() == 0 and boosters.claim_url() == GAME and boosters.earned("dag", 2, WHEN, "DAG lancé")
    broken = SimpleNamespace(add=lambda *a, **k: 1 / 0)  # notifications en panne : le lancement n'en souffre pas
    assert intecg.Boosters(broken, tmp_path / "c.json", chance=1).earned("dag", 3, WHEN, "DAG lancé") is False


def test_un_dag_lance_peut_rapporter_un_booster(sure, fake_airflow):
    result, watch = main._launch_watched("etl_demo", "integration", main.fiches.get_deployment("client-demo"))
    assert result.ok and watch
    [key] = keys_of(sure.claim_url())
    assert key.startswith(f"dag:{watch.id}:") and any(n.key == f"intecg:{key}" for n in main.notifications.all())


def test_un_agent_lance_peut_rapporter_un_booster(sure):
    r = main.claude.launch(main.fiches.get_deployment("client-demo"), "visit_histo")
    assert r.ok
    [key] = keys_of(sure.claim_url())
    assert key.startswith(f"agent:{main.claude.runs[0].id}:")


def test_un_lancement_refuse_ne_rapporte_rien(sure):
    client = TestClient(main.app)  # Airflow non configuré : rien n'est lancé
    client.post("/actions/injection/client-demo", data={"dag_id": "etl_demo", "padoa_env": "integration"})
    assert sure.waiting() == 0


# ------------------------------------------------------------ Bouton InteCG : mise à jour, démarrage, ouverture
@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Faux dépôt du jeu (package.json, paquets installés), port libre où rien n'écoute, aucune commande lancée."""
    folder = tmp_path / "intecg"
    (folder / "node_modules").mkdir(parents=True)
    (folder / "package.json").write_text("{}")
    (folder / "node_modules" / ".package-lock.json").write_text("{}")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv("INTECG_DIR", str(folder))
    monkeypatch.setenv("INTECG_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(intecg, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(intecg.flow_digger, "update", lambda repo: (True, ""))
    game = SimpleNamespace(path=folder, port=port, ran=[])
    monkeypatch.setattr(intecg.subprocess, "run", lambda cmd, **k: game.ran.append(cmd) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(intecg.subprocess, "Popen", lambda cmd, **k: game.ran.append(cmd))
    return game


def test_jeu_deja_lance_on_y_emmene_sans_rien_lancer(repo):
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", repo.port))
        listening.listen()
        assert intecg.start() == intecg.Launch(url=f"http://127.0.0.1:{repo.port}")
    assert repo.ran == []


def test_jeu_arrete_demarre_sur_son_port_apres_mise_a_jour(repo, monkeypatch):
    seen = []
    monkeypatch.setattr(intecg.flow_digger, "update", lambda folder: seen.append(folder) or (True, "a1b2c3d → e4f5a6b"))
    launch = intecg.start(wait=0.1)
    assert seen == [repo.path] and repo.ran == [["npm", "run", "dev", "--", "--port", str(repo.port), "--strictPort"]]
    assert "ne répond pas" in launch.error  # rien n'écoute : le faux lancement ne démarre rien
    assert "mis à jour a1b2c3d → e4f5a6b" in (repo.path.parent / "data" / "intecg.log").read_text()


def test_paquets_installes_s_ils_manquent_ou_si_le_verrou_a_change(repo):
    (repo.path / "node_modules" / ".package-lock.json").unlink()
    intecg.start(wait=0)
    assert [cmd[:2] for cmd in repo.ran] == [["npm", "install"], ["npm", "run"]]
    repo.ran.clear()
    (repo.path / "node_modules" / ".package-lock.json").write_text("{}")
    (repo.path / "package-lock.json").write_text("{}")
    os.utime(repo.path / "package-lock.json", (time.time() + 60,) * 2)
    intecg.start(wait=0)
    assert [cmd[:2] for cmd in repo.ran] == [["npm", "install"], ["npm", "run"]]


def test_mise_a_jour_impossible_rien_n_est_lance_sauf_si_on_force(repo, monkeypatch):
    monkeypatch.setattr(intecg.flow_digger, "update", lambda folder: (False, "git fetch a échoué : réseau"))
    launch = intecg.start(wait=0)
    assert launch.can_force and "git fetch a échoué" in launch.error and repo.ran == []
    intecg.start(wait=0, force=True)
    assert [cmd[:3] for cmd in repo.ran] == [["npm", "run", "dev"]]


def test_installation_en_echec_ou_depot_absent_dit_quoi_faire(repo, monkeypatch):
    (repo.path / "node_modules" / ".package-lock.json").unlink()
    monkeypatch.setattr(intecg.subprocess, "run", lambda cmd, **k: SimpleNamespace(returncode=1))
    assert "npm install" in intecg.start(wait=0).error and repo.ran == []
    (repo.path / "package.json").unlink()
    assert "INTECG_DIR" in intecg.start(wait=0).error


def test_lien_du_pied_de_page_et_route(repo, sure, monkeypatch):
    monkeypatch.setenv("INTECG_URL", f"http://127.0.0.1:{repo.port}")
    client = TestClient(main.app)
    page = client.get("/").text
    assert 'action="/outils/intecg"' in page and "/static/booster.js" in page and "à récupérer" not in page
    sober = TestClient(main.app, cookies={"jarvis_affichage": "sobre"}).get("/").text  # vue classique : le lien et le booster aussi
    assert 'action="/outils/intecg"' in sober and "/static/booster.js" in sober
    assert client.post("/outils/intecg").status_code == 403  # pas depuis une page de Jarvis
    assert sure.earned("dag", 1, WHEN, "DAG lancé") and "InteCG ↗ · 1 booster à récupérer" in client.get("/").text
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", repo.port))
        listening.listen()
        r = client.post("/outils/intecg", headers={"origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303 and re.fullmatch(rf"http://127\.0\.0\.1:{repo.port}/\?jarvis=dag:1:20261127103000:[0-9a-f]{{8}}", r.headers["location"])
    assert "à récupérer" not in client.get("/").text  # porté au jeu : le lien ne l'annonce plus
    assert client.get("/outils/intecg", follow_redirects=False).headers["location"] == "/"


def test_sans_depot_du_jeu_le_lien_ouvre_le_jeu_du_poste(sure, tmp_path, monkeypatch):
    """Cas courant : Jarvis ici, le jeu sur le Mac du joueur. Rien n'est lancé ni vérifié depuis la machine de Jarvis."""
    monkeypatch.setenv("INTECG_DIR", str(tmp_path))
    monkeypatch.setattr(intecg, "start", lambda **k: pytest.fail("rien à démarrer sans dépôt du jeu"))
    sure.earned("agent", 3, WHEN, "Agent lancé")
    r = TestClient(main.app).post("/outils/intecg", headers={"origin": "http://testserver"}, follow_redirects=False)
    assert r.status_code == 303 and keys_of(r.headers["location"])[0].startswith("agent:3:")


def test_intecg_coupe_ni_lien_ni_booster():
    client = TestClient(main.app)  # conftest : INTECG_URL=aucun
    page = client.get("/").text
    assert "/outils/intecg" not in page and "booster.js" not in page
    assert client.post("/outils/intecg", headers={"origin": "http://testserver"}).status_code == 404
