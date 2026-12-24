"""La PR unique d'une branche de travail (branch_pr.py), sur un vrai dépôt git et un faux gh : rien ne sort de la machine."""
import json
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jarvis import branch_pr, main
from jarvis.sources.claude_runner import AgentRun
from jarvis.sources.pulls import PullRequests
from test_cockpit import FICHE, in_cockpit

DAGS = "dags/config_deployment.py"
START = "ACME = [\n    'firm',\n]\n\n\n\n\n\nAUTRE = [\n    'firm',\n]\n"
LINK = "https://github.com/exemple/depot/pull/7"


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """Clone sur la branche « travail », avec son origin ; gh est remplacé : `calls` garde ses commandes, `prs` ses PR ouvertes."""
    origin, repo = tmp_path / "origin.git", tmp_path / "clone"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
    git(repo, "config", "user.email", "t@t"), git(repo, "config", "user.name", "t")
    (repo / "dags").mkdir()
    (repo / DAGS).write_text(START)
    git(repo, "add", "."), git(repo, "commit", "-qm", "départ"), git(repo, "push", "-q", "origin", "HEAD:main"), git(repo, "switch", "-qc", "travail")
    calls, prs, real = [], [], branch_pr._run

    def run(folder, *command, **options):
        if command[0] != "gh":
            return real(folder, *command, **options)
        calls.append(command)
        if command[2] == "create":
            prs.append({"number": 7, "url": LINK, "isDraft": True})
            return SimpleNamespace(returncode=0, stdout=(LINK + "\n").encode(), stderr=b"")
        return SimpleNamespace(returncode=0, stdout=json.dumps(prs).encode(), stderr=b"")
    monkeypatch.setattr(branch_pr, "_run", run)
    return SimpleNamespace(repo=repo, origin=origin, calls=calls, prs=prs, state=branch_pr.BranchPr(tmp_path / "pr.json", lambda: repo))


def test_only_the_part_of_jarvis_is_committed_in_a_file_the_person_is_editing(clone):
    file = clone.repo / DAGS
    file.write_text(START.replace("AUTRE = [\n", "AUTRE = [\n    'a_moi',\n"))  # en cours, à la personne
    before = branch_pr.read(clone.repo, [DAGS, "src/nouveau.py"])
    file.write_text(file.read_text().replace("ACME = [\n", "ACME = [\n    'employee',\n"))  # le DAG créé
    (clone.repo / "src").mkdir()
    (clone.repo / "src/nouveau.py").write_text("MAPPING = {}\n")
    after = branch_pr.read(clone.repo, [DAGS, "src/nouveau.py"])
    assert branch_pr.commit_part(clone.repo, "travail", before, after, "[FEAT](acme) DAG : employee") == [DAGS, "src/nouveau.py"]
    committed = git(clone.repo, "show", f"HEAD:{DAGS}")
    assert "'employee'" in committed and "a_moi" not in committed
    assert "a_moi" in file.read_text() and "'employee'" in file.read_text()  # le clone n'a pas bougé
    assert branch_pr.dirty(clone.repo) == ([DAGS], []) and "'employee'" not in git(clone.repo, "diff")  # il ne reste que sa part à elle
    assert branch_pr.commit_part(clone.repo, "travail", after, after, "rien") == []


@pytest.mark.parametrize("case, why", [("mêmes lignes", "mêmes lignes que tes modifications"), ("préparé", "déjà préparés"), ("ailleurs", "n'est plus sur travail"),
                                       ("nouveau", "n'est pas encore commité")])
def test_when_the_two_parts_cannot_be_told_apart_nothing_is_committed(clone, case, why):
    name = DAGS
    file = clone.repo / DAGS
    if case == "nouveau":
        name, file = "a_moi.py", clone.repo / "a_moi.py"
    file.write_text(START.replace("    'firm',\n]\n\n", "    'firm',\n    'a_moi',\n]\n\n", 1))
    before = branch_pr.read(clone.repo, [name])
    file.write_text(file.read_text().replace("    'a_moi',\n", "    'a_moi',\n    'employee',\n"))
    if case == "préparé":
        git(clone.repo, "add", DAGS)
    if case == "ailleurs":
        git(clone.repo, "switch", "-qc", "autre")
    head, status = git(clone.repo, "rev-parse", "HEAD"), git(clone.repo, "status", "--porcelain")
    with pytest.raises(branch_pr.Refused, match=why):
        branch_pr.commit_part(clone.repo, "travail", before, branch_pr.read(clone.repo, [name]), "x")
    assert git(clone.repo, "rev-parse", "HEAD") == head and git(clone.repo, "status", "--porcelain") == status


def test_a_refused_commit_leaves_the_index_as_it_was(clone):
    hook = clone.repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'error: refus du hook' >&2\nexit 1\n")
    hook.chmod(0o755)
    before = branch_pr.read(clone.repo, [DAGS])
    (clone.repo / DAGS).write_text(START + "B = 1\n")
    with pytest.raises(branch_pr.Refused, match="refus du hook"):
        branch_pr.commit_part(clone.repo, "travail", before, branch_pr.read(clone.repo, [DAGS]), "x")
    assert not git(clone.repo, "diff", "--cached") and "B = 1" in git(clone.repo, "diff")


def test_the_branch_has_one_pr_opened_as_a_draft_then_kept(clone):
    (clone.repo / DAGS).write_text(START + "B = 1\n")
    save = lambda repo: branch_pr.commit_files(repo, "travail", [DAGS], "un")
    assert clone.state.update("travail", "acme-sst", "acme", save) == (LINK, "")
    create = next(c for c in clone.calls if c[2] == "create")
    assert "--draft" in create and "[FEAT](acme) travail" in create
    assert git(clone.origin, "log", "-1", "--format=%s", "travail").strip() == "un"
    git(clone.repo, "commit", "-q", "--allow-empty", "-m", "deux")
    assert branch_pr.unpushed(clone.repo, "travail") == 1
    assert clone.state.update("travail", "autre", "autre") == (LINK, "") and sum(c[2] == "create" for c in clone.calls) == 1  # la même PR
    assert git(clone.origin, "log", "-1", "--format=%s", "travail").strip() == "deux" and branch_pr.unpushed(clone.repo, "travail") == 0
    known = clone.state.get("travail")
    assert known["url"] == LINK and known["clients"] == ["acme-sst", "autre"] and clone.state.get("main") == {}


def test_never_a_main_branch_never_a_forced_push(clone):
    for branch in ("main", "master", ""):
        with pytest.raises(branch_pr.Refused, match="rien n'est poussé"):
            branch_pr.publish(clone.repo, branch, "acme")
    git(clone.repo, "commit", "-q", "--allow-empty", "-m", "d'un collègue"), git(clone.repo, "push", "-q", "origin", "travail")
    git(clone.repo, "reset", "-q", "--hard", "HEAD~1"), git(clone.repo, "commit", "-q", "--allow-empty", "-m", "à moi")
    url, problem = clone.state.update("travail", "acme-sst", "acme")
    assert not url and "push refusé" in problem and "rejected" in problem and not clone.calls
    assert git(clone.origin, "log", "-1", "--format=%s", "travail").strip() == "d'un collègue"
    assert clone.state.get("travail")["problem"] == problem  # montré dans « En cours »


def test_only_the_checked_files_leave(clone):
    (clone.repo / DAGS).write_text(START + "B = 1\n")
    (clone.repo / "a.txt").write_text("a"), (clone.repo / "export.csv").write_text("b")
    assert branch_pr.dirty(clone.repo) == ([DAGS], ["a.txt", "export.csv"])
    branch_pr.commit_files(clone.repo, "travail", ["a.txt"], "un fichier")
    assert git(clone.repo, "show", "--name-only", "--format=").split() == ["a.txt"] and branch_pr.dirty(clone.repo) == ([DAGS], ["export.csv"])
    with pytest.raises(branch_pr.Refused, match="n'est plus modifié"):
        branch_pr.commit_files(clone.repo, "travail", ["../ailleurs"], "x")


def test_a_created_dag_goes_to_the_pr_without_the_edits_in_progress(clone, monkeypatch):
    sent = []
    monkeypatch.setattr(main.claude, "orchestrator_dir", clone.repo)
    monkeypatch.setattr(main.branch_prs, "update_later", lambda branch, slug, customer, commit: sent.append((branch, slug, customer, commit(clone.repo))))
    run = AgentRun(id=9, slug="_libre", client="Libre", subject="x", branch="", prompt="", started_at=datetime.now(), status="terminé", category=main.dag_creation.CATEGORY)
    start = lambda: main._Creation("travail", SimpleNamespace(slug="acme-sst", orchestrator=["acme"]), ["employee"], branch_pr.read(clone.repo, [DAGS]), {})
    main._creation_starts[9] = start()
    main._agent_ended(run)  # Claude n'a rien ajouté : rien ne part
    assert not sent and 9 in main._creation_starts  # il a pu poser une question : le DAG viendra au passage suivant
    (clone.repo / DAGS).write_text(START.replace("ACME = [\n", "ACME = [\n    'employee',\n"))
    main._agent_ended(run)
    main._agent_ended(run)  # la même fin vue deux fois
    assert sent == [("travail", "acme-sst", "acme", True)] and git(clone.repo, "log", "-1", "--format=%s").strip() == "[FEAT](acme) DAG : employee"
    main._creation_starts[9] = start()
    (clone.repo / DAGS).write_text(START)
    run.status = "échec"
    main._agent_ended(run)
    assert len(sent) == 1  # un agent en échec n'envoie rien


def test_the_branch_menu_lists_what_is_not_sent_and_sends_the_checked_files(clone, demo_today, monkeypatch):
    monkeypatch.setattr(main.claude, "orchestrator_dir", clone.repo)
    monkeypatch.setattr(main.claude, "runs", [])
    monkeypatch.setattr(main, "branch_prs", clone.state)
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="travail", version="v"))
    monkeypatch.setattr(main.dag_source, "refresh", lambda force=False: None)
    monkeypatch.setattr(main.dag_source, "status", lambda versioned: {"label": "travail"})
    (clone.repo / DAGS).write_text(START + "B = 1\n"), (clone.repo / "export.csv").write_text("b")
    c = in_cockpit()
    menu = c.get(f"/dags/branche?retour={FICHE}").text
    assert f'value="{DAGS}" checked' in menu and 'value="export.csv">' in menu and "Pas de PR ouverte par Jarvis" in menu  # un fichier nouveau n'est pas coché d'office
    assert "Écris le message du commit." in c.post("/dags/branche/pr", data={"fichier": DAGS, "retour": FICHE}).text and not clone.calls
    sent = c.post("/dags/branche/pr", data={"fichier": DAGS, "message": "Ma modification", "retour": FICHE}).text
    assert "PR à jour." in sent and f'href="{LINK}"' in sent and "export.csv" in sent and f'value="{DAGS}"' not in sent
    assert git(clone.origin, "log", "-1", "--format=%s", "travail").strip() == "Ma modification"
    live = c.get(f"{FICHE}/en-cours").text
    assert "PR de la branche travail" in live and LINK in live
    monkeypatch.setattr(main.pulls, "ended", lambda url, since: url == LINK)  # fusionnée : son lien disparaît des deux endroits
    assert LINK not in c.get(f"{FICHE}/en-cours").text and LINK not in c.get("/dags/branche").text
    nowhere = clone.repo.parent / "absent"  # git muet ou clone parti : des listes vides, pas de page en erreur
    assert branch_pr.dirty(nowhere) == ([], []) and branch_pr.listed(nowhere, "src") == [] and branch_pr.unpushed(nowhere, "travail") == 0


def test_nothing_leaves_from_a_main_branch(clone, demo_today, monkeypatch):
    monkeypatch.setattr(main.claude, "orchestrator_dir", clone.repo)
    monkeypatch.setattr(main.claude, "runs", [])
    monkeypatch.setattr(main, "branch_prs", clone.state)
    monkeypatch.setattr(main.dag_source, "current", lambda: SimpleNamespace(label="main", version="v"))
    git(clone.repo, "switch", "-q", "main")
    c = in_cockpit()
    assert "Rien n&#39;est poussé : le clone est sur main" in c.post("/dags/branche/pr", data={"message": "x"}).text and "Mettre à jour la PR" not in c.get("/dags/branche").text


def test_a_merged_pr_leaves_the_running_list_and_doubt_keeps_it(tmp_path):
    raw = lambda n: {"number": n, "url": f"https://github.com/exemple/depot/pull/{n}", "createdAt": "2026-12-01T00:00:00Z"}
    pulls = PullRequests(tmp_path, run=lambda folder, command: json.dumps([raw(8)]), store=tmp_path / "h.json", background=False)
    past, future = datetime.now() - timedelta(hours=1), datetime.now() + timedelta(hours=1)
    assert pulls.ended(raw(7)["url"], past) and not pulls.ended(raw(8)["url"], past)
    assert not pulls.ended(raw(7)["url"], future)  # la liste a été lue avant : la PR vient peut-être d'être ouverte
    assert not pulls.ended("https://github.com/exemple/autre/pull/7", past)  # un autre dépôt : on ne sait pas
    down = PullRequests(tmp_path, run=lambda folder, command: "pas du json", store=tmp_path / "h.json", background=False)
    assert not down.ended(raw(7)["url"], past)
