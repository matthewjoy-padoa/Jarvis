"""Lanceur réel des agents, avec un faux `claude` et un dépôt git jetable (aucun appel réseau, aucun vrai Claude)."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.sources.claude_runner import (Ask, BASE_DENIED, FREE_KEY, INSTRUCTION, RESUME_INSTRUCTION, WAITING, AgentRun, ClaudeRunner, agent_branch,
                                               agent_questions, answer_text, chosen_answer, find_pr, final_status, session_folders, session_grants, session_groups,
                                               free_subject, read_log, read_tokens, report_of, split_questions, thread)
from jarvis.safe_write import write_json
from jarvis.sources import claude_runner
from jarvis.sources.notifications import NotificationStore

from conftest import instant_agents

FAKE_CLAUDE = r'''
import json, os, sys, time
brief = sys.stdin.read()
mode = os.environ.get("FAKE_MODE", "ok")
open("argv.json", "w").write(json.dumps({"argv": sys.argv[1:], "brief": brief, "cwd": os.getcwd(),
                                         "secret": os.environ.get("AIRFLOW_PASSWORD")}))
def say(e): print(json.dumps(e), flush=True)
say({"type": "system", "subtype": "init", "session_id": "sess-" + os.path.basename(os.getcwd())})
say({"type": "assistant", "message": {"content": [{"type": "text", "text": "Je lis le brief."},
     {"type": "tool_use", "name": "Bash", "input": {"command": "uv run pytest tests"}}]}})
say({"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "Permission refusée"}]}})
# contexte injecté par un hook au démarrage : ses liens de PR ne sont pas ceux de l'agent
say({"type": "system", "subtype": "hook_response", "output": "Backlog : https://github.com/padoa/integration-orchestrator/pull/3629"})
if mode == "slow":
    time.sleep(30)
if mode == "ask":  # une action demande une autorisation : Claude Code lance le hook reçu par --settings et suit sa décision
    import subprocess
    settings = json.loads(sys.argv[sys.argv.index("--settings") + 1])
    payload = {"tool_name": "Bash", "tool_input": {"command": "git commit -m essai", "description": "Commiter le correctif"},
               "permission_suggestions": [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git commit *"}],
                                           "behavior": "allow", "destination": "localSettings"}]}
    done = subprocess.run(settings["hooks"]["PermissionRequest"][0]["hooks"][0]["command"], shell=True, input=json.dumps(payload),
                          capture_output=True, text=True)
    say({"type": "result", "subtype": "success", "num_turns": 1, "session_id": "sess-" + os.path.basename(os.getcwd()),
         "result": "Décision reçue : " + done.stdout})
    sys.exit(0)
if mode == "question":
    say({"type": "result", "subtype": "success", "num_turns": 2, "session_id": "sess-" + os.path.basename(os.getcwd()),
         "result": "Je n'ai rien modifié.\n\n**Questions :**\n1. Correctif au niveau client ou logiciel ?"})
    sys.exit(0)
if mode == "fail":
    say({"type": "result", "subtype": "error_during_execution", "result": "", "num_turns": 2})
    sys.exit(1)
say({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "pr", "name": "Bash", "input": {"command": "gh pr create --draft"}}]}})
say({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "pr", "content": "https://github.com/padoa/integration-orchestrator/pull/4242"}]}})
say({"type": "result", "subtype": "success", "num_turns": 3, "total_cost_usd": 0.42,
     "result": "Cause : mapping.py:12. PR : https://github.com/padoa/integration-orchestrator/pull/4242"})
'''


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Clone de travail d'un « orchestrator » avec son origin, sur une autre branche avec une modif non commitée."""
    origin = tmp_path / "integration-orchestrator.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "orchestrator"
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "config", "user.email", "t@t"), _git(work, "config", "user.name", "t")
    (work / "a.txt").write_text("v1\n")
    _git(work, "add", "."), _git(work, "commit", "-qm", "init"), _git(work, "push", "-q", "origin", "HEAD:main")
    _git(work, "checkout", "-qb", "travail-en-cours")
    (work / "a.txt").write_text("modif locale\n")
    return work


@pytest.fixture
def fake_claude(tmp_path: Path) -> Path:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE)
    launcher = tmp_path / "claude"
    launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    launcher.chmod(0o755)
    return launcher


class D:  # fiche minimale
    slug, client, software = "acme", "Acme", "Preventiel"


class R:
    id, software, status, data_type, type_retour, resource, due, notion_url, content, ligne = "R-7", "", "Ouvert", "", "", "", None, "", [], ""


def _runner(repo: Path, claude: Path, tmp_path: Path, **kw) -> ClaudeRunner:
    return ClaudeRunner(repo, tmp_path / "agents", notifications=NotificationStore(tmp_path / "notifs.json"),
                        claude_bin=str(claude), add_dirs=(tmp_path / "vault",), **kw)


PATIENCE = 60  # secondes laissées à un vrai process sur une machine chargée ; l'attente finit dès que la condition est vraie


def _until(condition, timeout: float = PATIENCE) -> bool:
    end = time.time() + timeout
    while not (met := condition()) and time.time() < end:
        time.sleep(0.05)
    return bool(met)


def _wait(runner: ClaudeRunner, run_id: int) -> None:
    # Fin complète : statut final ET notification de CE passage envoyée (finished() enregistre l'état avant de notifier).
    # Après une reprise, la notification du passage d'avant existe déjà : l'accepter rendait la main avant l'enregistrement.
    def done() -> bool:
        run = runner.get(run_id)
        key = f"agent:{run_id}:{(run.passage_started_at or run.started_at).isoformat()}"
        if run.chat:  # une discussion ne notifie pas : sa fin est enregistrée (non lue) dans le fichier des agents
            saved = json.loads(runner.state_file.read_text()) if runner.state_file.is_file() else []
            return not run.running and any(i["id"] == run_id and i["status"] == run.status and i["unread"] for i in saved)
        return not run.running and (not runner.notifications or any(n.key == key for n in runner.notifications.all()))
    assert _until(done), "l'agent ne s'est pas terminé"


def test_real_agent_runs_in_its_own_worktree_and_finds_the_pr(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("AIRFLOW_PASSWORD", "ne-doit-pas-fuiter")
    runner = _runner(repo, fake_claude, tmp_path)
    result = runner.launch_retour(D, R, prompt="Brief relu")
    assert result.ok and not result.simulated and "Agent #1 lancé" in result.message
    _wait(runner, 1)
    run = runner.get(1)
    assert run.status == "terminé" and run.pr_url.endswith("/pull/4242") and run.cost_usd == 0.42
    assert "mapping.py:12" in run.summary

    worktree = Path(run.worktree)
    assert worktree == repo / ".claude" / "worktrees" / "jarvis" / "fix-acme-r-7"
    seen = json.loads((worktree / "argv.json").read_text())
    assert seen["brief"] == "Brief relu" and seen["argv"][:2] == ["-p", INSTRUCTION] and seen["secret"] is None
    assert seen["argv"][seen["argv"].index("--add-dir") + 1] == str(tmp_path / "vault")
    assert seen["argv"].index("--allowedTools") > seen["argv"].index("--add-dir")  # options variadiques en dernier
    assert _git(worktree, "branch", "--show-current").strip() == "fix-acme-r-7"
    assert (worktree / "a.txt").read_text() == "v1\n"  # depuis origin/main
    # le checkout de travail n'a pas bougé
    assert _git(repo, "branch", "--show-current").strip() == "travail-en-cours"
    assert (repo / "a.txt").read_text() == "modif locale\n"

    kinds = [k for k, _ in read_log(runner.log_path(run))]
    assert kinds == ["texte", "outil", "refus", "outil", "fin"]  # le second : gh pr create
    notif = runner.notifications.all()[0]
    assert "terminé" in notif.title and notif.link == "/agents/1"


def test_failed_agent_is_reported(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "fail")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 1)
    run = runner.get(1)
    assert run.status == "échec" and "Code de sortie 1" in run.summary and not run.pr_url


def test_agent_can_be_stopped_and_relaunch_reuses_worktree(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _until(lambda: runner._procs.get(1))
    again = runner.launch_retour(D, R, prompt="y")
    assert not again.ok and "déjà sur la branche" in again.message
    assert runner.stop(1)
    _wait(runner, 1)
    assert runner.get(1).status == "arrêté"

    monkeypatch.setenv("FAKE_MODE", "ok")
    runner.launch_retour(D, R, prompt="z")
    _wait(runner, 2)
    assert runner.get(2).status == "terminé" and runner.get(2).worktree == runner.get(1).worktree


def test_missing_orchestrator_is_refused_with_what_to_do(tmp_path, fake_claude):
    """Plus de simulation : sans clone de l'orchestrator, Jarvis le dit au lieu de faire semblant."""
    result = _runner(tmp_path / "absent", fake_claude, tmp_path).launch_retour(D, R, prompt="x")
    assert not result.ok and not result.simulated and "ORCHESTRATOR_DIR" in result.message


def test_missing_claude_is_refused_with_what_to_do(repo, tmp_path):
    result = ClaudeRunner(repo, tmp_path / "agents", claude_bin=str(tmp_path / "pas-de-claude")).launch_retour(D, R, prompt="x")
    assert not result.ok and "CLAUDE_BIN" in result.message


def test_worktree_failure_ends_in_failure(tmp_path, fake_claude):
    broken = tmp_path / "pas-un-depot"
    _git(tmp_path, "init", "-q", str(broken))  # se dit clone de l'orchestrator, mais son origin n'existe pas : le worktree échoue
    _git(broken, "remote", "add", "origin", str(tmp_path / "integration-orchestrator-absent.git"))  # jamais le réseau
    runner = _runner(tmp_path / "pas-un-depot", fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 1)
    assert runner.get(1).status == "échec" and "Worktree impossible" in runner.get(1).summary


def test_history_survives_restart_and_running_agents_become_interrupted(tmp_path):
    first = instant_agents(ClaudeRunner(tmp_path, tmp_path / "agents"))
    first.launch_retour(D, R, prompt="fini aussitôt")
    first.runs[0].status = "en cours"  # comme si Jarvis s'était arrêté pendant le travail
    first._save()
    second = instant_agents(ClaudeRunner(tmp_path, tmp_path / "agents"))
    assert [r.id for r in second.runs] == [1] and second.runs[0].status == "interrompu"
    assert isinstance(second.runs[0].started_at, datetime)
    second.launch_retour(D, R, prompt="encore")
    assert second.runs[0].id == 2


def test_max_running_agents(repo, fake_claude, tmp_path):
    runner = _runner(repo, fake_claude, tmp_path, max_running=0)
    result = runner.launch_retour(D, R, prompt="x")
    assert not result.ok and "Déjà 0 agent(s)" in result.message and runner.runs == []


def _bash(command: str, output: str, ref: str = "t1", error: bool = False) -> str:
    """Une commande de l'agent et sa réponse, comme dans son journal."""
    return "\n".join(json.dumps(e) for e in (
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ref, "name": "Bash", "input": {"command": command}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ref, "content": output, "is_error": error}]}}))


def test_an_old_run_loses_a_pr_it_only_read_and_its_log_is_read_once(tmp_path):
    first = ClaudeRunner(tmp_path, tmp_path)
    old = {"slug": "x", "client": "X", "subject": "s", "branch": "", "prompt": "", "started_at": "2026-12-22T10:00:00", "ended_at": "2026-12-22T10:05:00", "status": "terminé",
           "pr_url": "https://github.com/a/b/pull/9"}
    first.state_file.write_text(json.dumps([{**old, "id": 1}, {**old, "id": 2}]), encoding="utf-8")
    log = tmp_path / "1.jsonl"
    log.write_text(_bash("git log", old["pr_url"]), encoding="utf-8")
    runs = ClaudeRunner(tmp_path, tmp_path).runs
    assert [r.pr_url for r in runs] == ["", old["pr_url"]]  # le second n'a plus de journal : on ne peut pas trancher, il reste
    log.write_text(_bash("gh pr create", old["pr_url"]), encoding="utf-8")
    assert [r.pr_url for r in ClaudeRunner(tmp_path, tmp_path).runs][0] == ""  # déjà corrigé : journal pas relu


def test_find_pr_keeps_only_a_pr_the_agent_made():
    link = "https://github.com/a/b/pull/{}".format
    report = lambda text: json.dumps({"type": "result", "result": text})
    assert find_pr(_bash("cd x && gh pr create --draft", f"Creating…\n{link(22)}\n")) == link(22)
    assert find_pr(_bash("gh pr create", link(1)) + "\n" + _bash("gh pr create", link(2), "t2") + "\n" + _bash("git log", link(9), "t3")) == link(2)
    # lue ou citée, elle n'est pas à lui : historique git, liste, note, hook, phrase de l'agent, création refusée
    assert find_pr(_bash("git log --oneline", link(12)) + "\n" + report(f"Voir aussi {link(12)}")) == ""
    assert find_pr(_bash("gh pr create", f"existe déjà : {link(3)}", error=True)) == ""
    assert find_pr(json.dumps({"type": "system", "subtype": "hook_response", "output": link(9)})) == "" and find_pr("voir " + link(1)) == "" and find_pr("") == ""
    # il a poussé sur une PR qui existait et la cite dans son compte rendu : c'est bien la sienne
    assert find_pr(_bash("git -C /x push origin sujet", "ok") + "\n" + report(f"Ajouté à {link(93)}.")) == link(93)
    assert find_pr(_bash("git stash list", "push") + "\n" + report(f"Comme {link(93)}.")) == ""


def test_bad_branch_corrupt_history_and_orphan_dir(repo, fake_claude, tmp_path):
    runner = _runner(repo, fake_claude, tmp_path)
    assert agent_branch("fix", "acme", "../../Étape 2") == "fix-acme-etape-2"  # jamais de chemin ni de caractère hors ref git

    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "agents.json").write_text("{tronqué")
    assert ClaudeRunner(repo, tmp_path / "agents").runs == []
    assert list((tmp_path / "agents").glob("agents.illisible-*"))

    (runner.worktrees_dir / "fix-acme-r-7").mkdir(parents=True)
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 1)
    assert runner.get(1).status == "échec" and "pas un worktree git" in runner.get(1).summary


def test_a_claude_folder_owned_by_root_is_refused_with_the_chown_to_type(repo, fake_claude, tmp_path):
    """Vu sur la VM : <orchestrator>/.claude appartenait à root, les worktrees des agents ne pouvaient pas s'y créer."""
    import os
    claude_dir = repo / ".claude"
    claude_dir.mkdir(exist_ok=True)
    claude_dir.chmod(0o555)  # non inscriptible, comme un dossier à root
    try:
        if os.access(claude_dir, os.W_OK):  # root : tout est inscriptible, le cas ne se reproduit pas
            pytest.skip("lancé en root")
        result = _runner(repo, fake_claude, tmp_path).launch_retour(D, R, prompt="x")
        assert not result.ok and "sudo chown -R" in result.message and str(claude_dir) in result.message
    finally:
        claude_dir.chmod(0o755)


def test_jarvis_itself_is_never_taken_for_the_orchestrator(tmp_path, fake_claude):
    """Vu sur la VM : ORCHESTRATOR_DIR vide valait « . », le dossier de Jarvis ; l'agent a travaillé dans un clone de Jarvis."""
    from jarvis.config import PROJECT_ROOT
    result = _runner(PROJECT_ROOT, fake_claude, tmp_path).launch_retour(D, R, prompt="x")
    assert not result.ok and "n'est pas un clone de integration-orchestrator" in result.message


def test_an_empty_orchestrator_setting_falls_back_to_the_default(monkeypatch):
    from jarvis.config import load_settings
    monkeypatch.setenv("ORCHESTRATOR_DIR", "")
    assert str(load_settings().orchestrator_dir).endswith("integration-orchestrator")


def test_git_clones_are_found_under_the_home_folder_most_recently_fetched_first(tmp_path):
    """Les dépôts git dont l'origine est integration-orchestrator, le plus récemment mis à jour d'abord. Ni un autre dépôt,
    ni un worktree, ni un clone trop profond, ni node_modules ; un dossier personnel lui-même versionné ne bloque pas."""
    from jarvis.config import git_clones

    def make_clone(path, origin, fetched=None):
        path.mkdir(parents=True)
        _git(path, "init", "-q")
        _git(path, "remote", "add", "origin", origin)
        if fetched:
            (path / ".git" / "FETCH_HEAD").write_text("")
            os.utime(path / ".git" / "FETCH_HEAD", (fetched, fetched))
        return path
    url = "git@github.com:exemple/integration-orchestrator.git"
    old = make_clone(tmp_path / "integration-orchestrator", url, fetched=1_000)
    recent = make_clone(tmp_path / "Dev" / "integration-orchestrator", url, fetched=2_000)
    other = make_clone(tmp_path / "Dev" / "autre", "git@github.com:exemple/autre.git")
    make_clone(tmp_path / "a" / "b" / "c" / "d" / "e" / "integration-orchestrator", url)  # trop profond (six niveaux)
    make_clone(tmp_path / "node_modules" / "integration-orchestrator", url)
    (tmp_path / "Dev" / "worktree").mkdir()
    (tmp_path / "Dev" / "worktree" / ".git").write_text("gitdir: ailleurs")  # worktree : .git est un fichier
    wanted = {"integration-orchestrator": [recent, old], "autre": [other], "absent": []}  # un seul parcours pour tous les noms
    assert git_clones(tuple(wanted), tmp_path) == wanted
    _git(tmp_path, "init", "-q")  # dossier personnel lui-même versionné (dotfiles) : on cherche quand même
    assert git_clones(tuple(wanted), tmp_path) == wanted


def test_log_events_whose_message_is_text_do_not_break_the_agent_page(tmp_path):
    """Claude Code 2.1.326 écrit des événements où « message » est un texte : la page de l'agent plantait (erreur 500)."""
    from datetime import datetime
    from jarvis.sources import review
    from jarvis.sources.claude_runner import AgentRun, message_of
    log = tmp_path / "1.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in (
        {"type": "system", "message": "texte simple"},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
    )), encoding="utf-8")
    run = AgentRun(1, "acme", "Acme", "retour R-1", "fix-acme-r-1", "brief", datetime(2026, 11, 18, 9), "terminé")
    assert message_of({"message": "texte"}) == {} and message_of({"message": {"a": 1}}) == {"a": 1}
    review.build(run, log)  # ne lève plus


def test_questions_are_recognised_only_when_the_report_asks_them():
    assert split_questions("Rien modifié.\n\nQuestions :\n1. Client ou logiciel")[1]
    assert split_questions("Rien modifié. Faut-il corriger au niveau client ou logiciel ?")[1]
    assert not split_questions("Cause : mapping.py:12. Tests verts.")[1] and not split_questions("")[1]


def test_an_agent_that_stops_on_questions_waits_for_an_answer(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "question")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    run = runner.get(1)
    assert run.status == WAITING and run.group == "todo" and not run.pr_url  # pas un « terminé » vert
    assert run.session_id == "sess-fix-acme-r-7"
    notif = runner.notifications.all()[0]
    assert WAITING in notif.title and notif.level == "warning" and "client ou logiciel" in notif.detail


def test_the_answer_resumes_the_same_session_in_the_same_worktree(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "question")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    monkeypatch.setenv("FAKE_MODE", "ok")
    worktree = runner.get(1).worktree
    result = runner.reply(1, "  Au niveau client.  ")
    assert result.ok and "Agent #1 reprend avec ta réponse" in result.message and result.run_id == "1"
    _wait(runner, 1)
    run = runner.get(1)
    assert len(runner.runs) == 1 and runner.follow_up(1) is None  # pas de nouvel agent : la même fiche a repris
    assert run.resume == "sess-fix-acme-r-7" and run.status == "terminé" and run.pr_url.endswith("/pull/4242") and run.worktree == worktree
    assert [p["status"] for p in run.passages] == [WAITING] and run.passages[0]["answer"] == "Au niveau client."
    assert ("réponse", "Au niveau client.") in runner.log(run)  # repère de reprise dans le journal, qui garde le premier passage
    assert run.duration >= run.passages[0]["ended_at"] - run.passages[0]["started_at"]
    assert run.num_turns == 5 and run.cost_usd == 0.42 and run.passages[0]["num_turns"] == 2  # totaux de la fiche, détail par passage
    reloaded = ClaudeRunner(repo, tmp_path / "agents").get(1)  # relu après redémarrage : passages et dates intacts
    assert reloaded.passages[0]["started_at"] == run.passages[0]["started_at"] and reloaded.duration == run.duration
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert seen["argv"][:2] == ["-p", RESUME_INSTRUCTION] and seen["argv"][seen["argv"].index("--resume") + 1] == "sess-fix-acme-r-7"
    assert seen["brief"] == "Au niveau client."  # la session a déjà le brief : seule la réponse part


def test_without_the_same_worktree_the_answer_restarts_from_the_brief(repo, fake_claude, tmp_path, monkeypatch):
    """Vu sur la VM : l'agent n°1 a tourné ailleurs (ORCHESTRATOR_DIR vide) ; sa session n'est pas reprenable depuis le bon dépôt."""
    monkeypatch.setenv("FAKE_MODE", "question")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    _git(repo, "worktree", "remove", "--force", runner.get(1).worktree)  # worktree disparu : la session n'est plus reprenable
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert runner.reply(1, "Au niveau client.").ok
    _wait(runner, 1)
    second = runner.get(1)
    seen = json.loads((Path(second.worktree) / "argv.json").read_text())
    assert second.resume == "" and "--resume" not in seen["argv"] and seen["argv"][:2] == ["-p", INSTRUCTION]
    assert seen["brief"].startswith("Brief relu") and "client ou logiciel ?" in seen["brief"] and "<reponse>\nAu niveau client." in seen["brief"]


def test_a_reply_needs_a_waiting_agent_and_an_answer(repo, fake_claude, tmp_path, monkeypatch):
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 1)
    assert not runner.reply(1, "oui").ok and not runner.reply(99, "oui").ok  # terminé avec PR, puis inconnu
    monkeypatch.setenv("FAKE_MODE", "question")
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 2)
    refused = runner.reply(2, "   ")
    assert not refused.ok and "Écris ta réponse" in refused.message and runner.get(2).status == WAITING


def test_agents_finished_on_questions_before_this_state_are_reclassified(tmp_path):
    state = tmp_path / "agents"
    state.mkdir()
    base = {"slug": "acme", "client": "Acme", "subject": "retour R-1", "branch": "fix-acme-r-1", "prompt": "x",
            "started_at": "2026-11-18T09:10:00", "ended_at": "2026-11-18T09:11:00", "status": "terminé"}
    (state / "agents.json").write_text(json.dumps([
        {**base, "id": 2, "summary": "Cause : a.py:1", "pr_url": "https://github.com/padoa/integration-orchestrator/pull/1"},
        {**base, "id": 1, "summary": "Rien modifié. Client ou logiciel ?"}]))
    runner = ClaudeRunner(tmp_path, state)
    assert runner.get(1).status == WAITING and runner.get(2).status == "terminé"


def test_when_the_resumed_agent_fails_the_answer_can_be_sent_again_from_the_brief(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "question")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    monkeypatch.setenv("FAKE_MODE", "fail")  # ex. session introuvable : --resume échoue
    assert runner.reply(1, "Au niveau client.").ok
    _wait(runner, 1)
    run = runner.get(1)
    assert run.status == "échec" and not runner.reply(1, "encore").ok  # en erreur : on relance, on ne répond plus
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert runner.relaunch(1).ok
    _wait(runner, 1)
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert run.status == "terminé" and run.resume == "" and len(runner.runs) == 1
    assert [p["status"] for p in run.passages] == [WAITING, "échec"]
    assert seen["brief"].startswith("Brief relu") and "<reponse>\nAu niveau client." in seen["brief"]  # la réponse repart avec le brief


def test_a_reading_discussion_is_tied_to_its_client_and_allows_only_its_reading_tools(repo, fake_claude, tmp_path):
    """Rapport des DAGs : une discussion ouverte par Jarvis au sujet d'un client, avec les seuls outils de lecture donnés."""
    runner = _runner(repo, fake_claude, tmp_path)
    tools = ("mcp__claude_ai_Slack__slack_read_channel", "mcp__claude_ai_Slack__slack_search_channels")
    assert runner.launch_about("Rapport des DAGs d'Acme sur recette.\n\nLis le canal.", "Rapport des DAGs · Acme · recette", "acme", "rapport DAG", tools).ok
    _wait(runner, 1)
    run = runner.get(1)
    assert run.chat and (run.about, run.category, run.name, run.grants) == ("acme", "rapport DAG", "Rapport des DAGs · Acme · recette", list(tools))
    assert not runner.worktrees_dir.exists() and Path(run.worktree) == repo  # ni worktree ni branche : il ne fait que lire
    argv = json.loads((repo / "argv.json").read_text())["argv"]
    assert argv[argv.index("--allowedTools") + 1:] == list(tools) and argv[argv.index("--permission-mode") + 1] == "default"
    assert _runner(repo, fake_claude, tmp_path).get(1).about == "acme"  # gardé après un redémarrage
    assert runner.launch_about("Crée le DAG de firm.", "Créer le DAG · Acme · firm", "acme", "création DAG").ok  # sans outil d'avance : tout se demande
    _wait(runner, 2)
    assert runner.get(2).grants == [] and "--allowedTools" not in json.loads((repo / "argv.json").read_text())["argv"]


def test_a_discussion_runs_in_the_working_clone_without_worktree_or_branch(repo, fake_claude, tmp_path, monkeypatch):
    """Page Claude : ce qui est écrit part tel quel à Claude Code, lancé dans le clone de travail comme dans un terminal.
    Ni worktree, ni branche, ni brief ; le message suivant reprend la session."""
    runner = _runner(repo, fake_claude, tmp_path)
    assert not runner.launch_free("   ").ok and not runner.runs  # rien d'écrit : rien ne part
    text = "Pourquoi le mapping 42 des visites est vide ?\n\nRegarde côté Preventiel."
    result = runner.launch_free(text, title="  Mapping   des visites ")
    assert result.ok and result.run_id == "1" and "discussion" in result.message and "branche" not in result.message
    _wait(runner, 1)
    run = runner.get(1)
    assert (run.slug, run.client, run.category, run.branch) == (FREE_KEY, "Libre", "discussion", "") and run.chat
    assert run.subject == "Pourquoi le mapping 42 des visites est vide ?" and run.name == "Mapping des visites"
    assert Path(run.worktree) == repo and run.status == "terminé" and run.session_id == "sess-orchestrator"
    assert not runner.worktrees_dir.exists() and _git(repo, "branch", "--format=%(refname:short)").split() == ["main", "travail-en-cours"]
    assert _git(repo, "branch", "--show-current").strip() == "travail-en-cours" and (repo / "a.txt").read_text() == "modif locale\n"
    seen = json.loads((repo / "argv.json").read_text())
    argv = seen["argv"]
    assert argv[:2] == ["-p", "--output-format"] and seen["brief"] == text and Path(seen["cwd"]).resolve() == repo.resolve()
    assert argv[argv.index("--permission-mode") + 1] == "default"  # ce qui n'est pas permis d'avance se demande
    frame = argv[argv.index("--append-system-prompt") + 1]
    assert "Ne crée ni branche, ni worktree, ni commit, ni PR" in frame and "logs des DAGs Airflow" in frame
    hook = json.loads(argv[argv.index("--settings") + 1])["hooks"]["PermissionRequest"][0]["hooks"][0]
    assert "permission_hook.py" in hook["command"] and hook["timeout"] == 3600
    assert "--allowedTools" not in argv  # rien de permis d'avance par Jarvis : Claude Code ne laisse passer seul que la lecture
    assert runner.notifications.all() == [] and run.unread  # pas de notification par réponse : la discussion est marquée non lue
    runner.mark_read(run)
    assert not run.unread and not ClaudeRunner(repo, tmp_path / "agents", claude_bin=str(fake_claude)).get(1).unread
    monkeypatch.setenv("FAKE_MODE", "question")  # Claude finit sur une question : c'est un message comme un autre, on lui répond en écrivant
    result = runner.say(1, "Et côté Kenora ?")
    assert result.ok and "branche" not in result.message
    _wait(runner, 1)
    seen = json.loads((repo / "argv.json").read_text())
    assert seen["brief"] == "Et côté Kenora ?" and seen["argv"][seen["argv"].index("--resume") + 1] == "sess-orchestrator"
    assert seen["argv"][:2] == ["-p", "--output-format"] and run.status == "terminé" and runner.can_say(run) and len(runner.runs) == 1
    archived = runner.archive(1)
    assert archived.ok and "Worktree gardé" not in archived.message and (repo / ".git").is_dir()  # le clone n'est pas un worktree à retirer


def test_a_discussion_runs_in_the_folder_you_choose(repo, fake_claude, tmp_path):
    """Sous le champ d'écriture, le dossier de travail d'une nouvelle discussion : le clone de l'orchestrator d'abord, puis
    les autres clones git de la machine. Seul un dossier de la liste est accepté."""
    home = tmp_path / "maison"
    for name in ("Dev/haw-backend-steroids", "Dev/Apps/Jarvis", "Dev/node_modules/paquet", ".cache/depot"):
        (home / name / ".git").mkdir(parents=True)  # node_modules et les dossiers cachés ne sont pas parcourus
    (home / "Dev" / "wt").mkdir()
    (home / "Dev" / "wt" / ".git").write_text("gitdir: ailleurs")  # un worktree : pas un dossier de travail à part
    runner = _runner(repo, fake_claude, tmp_path)
    runner.search_home = home
    assert runner.folders() == [repo, home / "Dev/haw-backend-steroids", home / "Dev/Apps/Jarvis"]
    back = home / "Dev/haw-backend-steroids"
    assert runner.launch_free("Où est le validator des visites ?", folder=str(back)).ok
    _wait(runner, 1)
    run = runner.get(1)
    seen = json.loads((back / "argv.json").read_text())
    assert run.workdir == str(back) and Path(run.worktree) == back and Path(seen["cwd"]).resolve() == back.resolve()
    assert f"dossier de travail haw-backend-steroids ({back})" in seen["argv"][seen["argv"].index("--append-system-prompt") + 1]
    assert runner.say(1, "Et le test ?").ok  # la suite reprend dans le même dossier
    _wait(runner, 1)
    assert json.loads((back / "argv.json").read_text())["brief"] == "Et le test ?" and "--resume" in json.loads((back / "argv.json").read_text())["argv"]
    refused = runner.launch_free("x", folder=str(tmp_path))  # un chemin hors de la liste
    assert not refused.ok and "Dossier inconnu" in refused.message and len(runner.runs) == 1
    assert runner.launch_free("Et ici ?", folder=str(repo)).ok and runner.get(2).workdir == ""  # l'orchestrator : la valeur par défaut


def test_a_discussion_opened_by_jarvis_remembers_what_was_allowed(repo, fake_claude, tmp_path, monkeypatch):
    """Rapport des DAGs, création d'un DAG : un simple « Autoriser » vaut pour toute la suite de la discussion, la même
    chose ne se redemande pas. Une discussion ouverte à la main garde ses deux boutons."""
    monkeypatch.setenv("FAKE_MODE", "ask")
    runner = _runner(repo, fake_claude, tmp_path)
    assert runner.launch_about("Crée le DAG de firm.", "Créer le DAG · Acme · firm", "acme", "création DAG").ok
    run = runner.get(1)
    _until(lambda: runner.pending(run))
    (ask,) = runner.pending(run)
    assert run.remembers and runner.answer(1, ask.id, "oui").ok
    _wait(runner, 1)
    decision = json.loads(run.summary.removeprefix("Décision reçue : "))["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == "allow" and decision["updatedPermissions"][0]["rules"] == [{"toolName": "Bash", "ruleContent": "git commit *"}]
    assert run.grants == ["Bash(git commit *)"]  # retenu : permis d'avance aux tours suivants
    # … et aux discussions suivantes de la même sorte, pas aux autres ; « Oublier » remet tout à zéro
    assert runner.kept("création DAG") == {"edits": False, "rules": ["Bash(git commit *)"]} and runner.kept_labels("création DAG") == ["Bash(git commit *)"]
    assert runner.kept("rapport DAG") == {"edits": False, "rules": []}
    assert runner.launch_about("Crée le DAG de visit_histo.", "Créer le DAG · Acme · visit_histo", "acme", "création DAG", ("mcp__lecture",)).ok
    again = runner.get(2)
    assert again.grants == ["mcp__lecture", "Bash(git commit *)"] and again.permission_mode == ""
    _until(lambda: runner.pending(again))
    assert json.loads((repo / "argv.json").read_text())["argv"][-3:] == ["--allowedTools", "mcp__lecture", "Bash(git commit *)"]
    assert runner.answer(2, runner.pending(again)[0].id, "non").ok
    _wait(runner, 2)
    assert _runner(repo, fake_claude, tmp_path).kept("création DAG")["rules"] == ["Bash(git commit *)"]  # gardé après un redémarrage
    runner.forget("création DAG")
    assert runner.kept("création DAG") == {"edits": False, "rules": []} and runner.kept_labels("création DAG") == []
    runner._keep_for("création DAG", True, [])  # des modifications acceptées : la discussion suivante part en modifications acceptées
    assert runner.kept_labels("création DAG") == ["modifications de fichiers"]
    assert not AgentRun(2, FREE_KEY, "Libre", "x", "", "x", datetime.now(), "terminé").remembers  # une discussion à toi : « Toujours » reste un choix


def test_a_discussion_asks_before_acting_and_the_answer_goes_back_to_claude(repo, fake_claude, tmp_path, monkeypatch):
    """Ce que Claude veut faire sans y être déjà autorisé se demande dans la discussion : le hook dépose la demande, Jarvis
    la montre et la notifie, la réponse revient à Claude Code. « Toujours » vaut pour la suite de la discussion, jamais plus."""
    monkeypatch.setenv("FAKE_MODE", "ask")
    runner = _runner(repo, fake_claude, tmp_path)

    def asked(run):
        _until(lambda: runner.pending(run))
        (ask,) = runner.pending(run)
        return ask

    runner.launch_free("Commite le correctif")
    run = runner.get(1)
    ask = asked(run)
    assert (ask.tool, ask.title, ask.target, ask.detail) == ("Bash", "lancer une commande", "Commiter le correctif", "git commit -m essai")
    assert ask.always == "Toujours autoriser Bash(git commit *)" and run.running
    _until(lambda: any("autorisation" in n.key for n in runner.notifications.all()))
    told = next(n for n in runner.notifications.all() if "autorisation" in n.key)
    assert told.title == "Claude demande une autorisation · Commite le correctif" and told.link == "/claude/1" and "lancer une commande" in told.detail
    assert not runner.answer(1, "../agents", "oui").ok and not runner.answer(99, ask.id, "oui").ok and runner.pending(run)  # seule une demande déposée se répond
    assert runner.answer(1, ask.id, "toujours").ok and not runner.pending(run)
    _wait(runner, 1)
    decision = json.loads(run.summary.removeprefix("Décision reçue : "))["hookSpecificOutput"]["decision"]
    assert decision == {"behavior": "allow", "updatedPermissions": [{"type": "addRules", "rules": [{"toolName": "Bash", "ruleContent": "git commit *"}],
                                                                     "behavior": "allow", "destination": "session"}]}  # pas dans les réglages du clone
    assert run.grants == ["Bash(git commit *)"] and run.permission_mode == "" and run.granted == run.grants and not runner.asks_dir(run).exists() and run.status == "terminé"
    assert not runner.answer(1, ask.id, "oui").ok  # plus rien n'attend
    runner.say(1, "Autre commit")  # au tour suivant, ce qui a été accordé pour la suite est permis d'avance ; une autre action se redemande
    ask = asked(run)
    argv = json.loads((repo / "argv.json").read_text())["argv"]
    assert argv[-2:] == ["--allowedTools", "Bash(git commit *)"] and argv[argv.index("--permission-mode") + 1] == "default"
    assert runner.answer(1, ask.id, "non").ok
    _wait(runner, 1)
    decision = json.loads(run.summary.removeprefix("Décision reçue : "))["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == "deny" and "Refusé par la personne dans Jarvis" in decision["message"] and run.grants == ["Bash(git commit *)"]
    runner.max_running = 1  # une discussion qui attend ton autorisation ne compte pas dans la limite des agents, et n'y est pas soumise
    runner.say(1, "Encore")  # discussion arrêtée pendant qu'une demande attend : la demande part avec elle
    asked(run)
    assert not runner._full() and runner.stop(1)
    _wait(runner, 1)
    assert run.status == "arrêté" and not runner.asks_dir(run).exists()
    (runner.asks_dir(run) / "vieille.json").parent.mkdir()  # demande restée d'un tour mort (Jarvis coupé) : jamais montrée au tour suivant
    (runner.asks_dir(run) / "vieille.json").write_text(json.dumps({"tool": "Bash", "input": {"command": "rm -rf x"}}))
    assert runner.relaunch(1).ok  # relancer une discussion arrêtée : sa session reprend, avec ton dernier message
    assert [a.detail for a in [asked(run)]] == ["git commit -m essai"] and not (runner.asks_dir(run) / "vieille.json").exists()
    seen = json.loads((repo / "argv.json").read_text())
    assert seen["brief"] == "Encore" and seen["argv"][seen["argv"].index("--resume") + 1] == "sess-orchestrator"
    gone = runner.pending(run)[0]
    (runner.asks_dir(run) / f"{gone.id}.json").unlink()  # le hook est parti (délai, tour fini) juste avant ta réponse : rien ne reste
    monkeypatch.setattr(runner, "pending", lambda r: [gone])
    other = runner.asks_dir(run) / "autre.json"  # une autre demande attend au même moment : elle reste
    other.write_text("{}")
    assert not runner.answer(1, gone.id, "oui").ok and [p.name for p in runner.asks_dir(run).iterdir()] == ["autre.json"]
    other.unlink()
    monkeypatch.undo()
    _wait(runner, 1)


def test_what_can_be_granted_for_the_rest_of_a_discussion():
    """Jarvis n'accorde « pour la suite » que les modifications de fichiers ou une règle, pour la session ; le reste est ignoré."""
    edits = {"type": "setMode", "mode": "acceptEdits", "destination": "session"}
    rule = {"type": "addRules", "rules": [{"toolName": "WebFetch"}, {"toolName": "Bash", "ruleContent": "uv run *"}, {"ruleContent": "x"}, "y"],
            "behavior": "allow", "destination": "projectSettings"}
    grants = session_grants([edits, rule, {"type": "setMode", "mode": "bypassPermissions", "destination": "session"},
                             {"type": "addRules", "rules": [{"toolName": "Bash"}], "behavior": "deny", "destination": "session"},
                             {"type": "addDirectories", "directories": ["/"], "destination": "session"}, "n'importe quoi"])
    assert grants == [edits, {"type": "addRules", "rules": [{"toolName": "WebFetch"}, {"toolName": "Bash", "ruleContent": "uv run *"}],
                              "behavior": "allow", "destination": "session"}]
    assert session_grants(None) == [] and session_grants("x") == []
    ask = Ask("a", "Edit", {"file_path": "src/a.py", "old_string": "x = 1\ny = 2", "new_string": "x = 3"}, grants)
    assert (ask.title, ask.target, ask.detail) == ("modifier un fichier", "src/a.py", "") and [(r.kind, r.text) for r in ask.diff[0].rows] == [("del", "x = 1"), ("del", "y = 2"), ("add", "x = 3")]
    assert ask.always == "Toujours autoriser toutes les modifications de fichiers, WebFetch, Bash(uv run *)"
    assert Ask("b", "mcp__x__envoyer", {"lignes": list(range(50))}).detail.endswith("… 14 lignes de plus")
    other = Ask("c", "Autre", {"url": "https://exemple.test", "x": 1})
    assert (other.title, other.target, other.always) == ("utiliser l'outil Autre", "https://exemple.test", "") and '"x": 1' in other.detail


def test_the_subject_of_a_discussion():
    assert free_subject("\n  Corrige   le transform\nsuite") == "Corrige le transform"
    long = free_subject("mot " * 40)
    assert len(long) == 80 and long.endswith("…")


def test_sessions_are_filed_like_in_a_messaging_app(repo, fake_claude, tmp_path):
    """Volet de la page Claude : les épinglées, puis tes dossiers par ordre alphabétique, puis le reste par date du dernier
    message. La plus récente d'abord dans chaque groupe ; une épinglée ne figure que dans « Épinglées »."""
    now = datetime(2026, 12, 4, 15, 0)

    def session(i, days, **kw):
        return AgentRun(i, FREE_KEY, "Libre", f"s{i}", "", "p", now - timedelta(days=days, hours=1), "terminé", **kw)

    sessions = [session(1, 0), session(2, 1), session(3, 6), session(4, 20), session(5, 90), session(6, 3, folder="sirh"),
                session(7, 0, folder="Mappings"), session(8, 2, folder="Mappings"), session(9, 40, pinned=True, folder="Mappings"),
                session(10, 9, passage_started_at=now - timedelta(minutes=5))]  # ancienne, mais tu viens de lui réécrire
    groups = session_groups(sessions, now)
    assert [(g.kind, g.label, [s.id for s in g.sessions]) for g in groups] == [
        ("epingle", "Épinglées", [9]), ("dossier", "Mappings", [7, 8]), ("dossier", "sirh", [6]), ("date", "Aujourd'hui", [10, 1]),
        ("date", "Hier", [2]), ("date", "7 derniers jours", [3]), ("date", "30 derniers jours", [4]), ("date", "Plus ancien", [5])]
    assert groups[1].key == "dossier:Mappings" and session_folders(sessions) == ["Mappings", "sirh"]
    assert session_groups([]) == [] and session_folders([]) == []
    runner = _runner(repo, fake_claude, tmp_path)
    runner.runs.append(session(1, 0))
    assert runner.file(1, "  Flux   SIRH  ").folder == "Flux SIRH" and runner.file(1, "x" * 60).folder == "x" * 40  # nom resserré, 40 caractères au plus
    assert runner.file(1, "").folder == "" and runner.file(99, "x") is None
    assert ClaudeRunner(repo, tmp_path / "agents", claude_bin=str(fake_claude)).get(1).folder == ""  # enregistré avec la fiche


def test_the_thread_of_a_session_reads_like_a_conversation():
    """Page Claude : la demande, puis par passage ce que l'agent a fait (journal découpé aux repères de Jarvis) et répondu."""
    run = AgentRun(1, FREE_KEY, "Libre", "s", "libre-s", "BRIEF", datetime.now(), "terminé", request="Ma demande", summary="Deuxième réponse",
                   passages=[{"summary": "Première réponse\n<questions>{}</questions>", "status": WAITING, "next": "réponse", "answer": "Au client"},
                             {"summary": "", "status": "échec", "next": "relance", "answer": ""}])
    lines = [("outil", "Bash ls"), ("texte", "Première réponse"), ("fin", "success · 2 tours"), ("réponse", "Au client"), ("refus", "non"),
             ("relance", "Relancé avec le même brief."), ("outil", "Read a.py"), ("texte", "Je regarde."), ("texte", "Deuxième réponse")]
    turns = thread(run, lines)
    assert [(t.role, t.text) for t in turns] == [("toi", "Ma demande"), ("claude", "Première réponse"), ("toi", "Au client"), ("claude", ""),
                                                 ("relance", ""), ("claude", "Deuxième réponse")]
    assert [t.steps for t in turns if t.role == "claude"] == [[("outil", "Bash ls")], [("refus", "non")], [("outil", "Read a.py"), ("texte", "Je regarde.")]]
    assert [t.status for t in turns if t.role == "claude"] == [WAITING, "échec", "terminé"] and not any(t.running for t in turns)
    assert [t.steps for t in thread(run, [("outil", "x")]) if t.role == "claude"] == [[], [], [("outil", "x")]]  # journal sans repère : le dernier seul
    run.request, run.status = "", "en cours"
    turns = thread(run, [])
    assert turns[0].text == "BRIEF" and turns[-1].running  # agent d'un retour : son brief ouvre le fil
    run.summary = ""  # pendant le tour, son dernier texte s'écrit déjà en réponse, et quitte la liste des actions
    live = thread(run, [("outil", "Read a.py"), ("texte", "Je regarde."), ("outil", "Bash ls"), ("texte", " La cause est ligne 12. ")])
    assert (live[-1].text, live[-1].steps) == ("La cause est ligne 12.", [("outil", "Read a.py"), ("texte", "Je regarde."), ("outil", "Bash ls")])
    assert thread(run, [("outil", "Read a.py")])[-1].text == ""  # rien écrit encore : seulement « Claude travaille… »


def test_a_finished_agent_carries_on_with_a_message(repo, fake_claude, tmp_path, monkeypatch):
    """« Continuer » sur la page d'un agent fini : comme une conversation, la même fiche repart, session reprise."""
    monkeypatch.setenv("FAKE_MODE", "question")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    run = runner.get(1)
    refused = runner.say(1, "Autre chose")
    assert not runner.can_say(run) and not refused.ok and "réponds à ses questions" in refused.message  # il attend des réponses
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert runner.reply(1, "Au niveau client.").ok
    _wait(runner, 1)
    assert run.status == "terminé" and runner.can_say(run)
    assert not runner.say(1, "  ").ok and not runner.say(99, "x").ok  # rien d'écrit, puis agent inconnu
    result = runner.say(1, "  Ajoute un test.  ")
    assert result.ok and "Agent #1 reprend avec ton message" in result.message and result.run_id == "1"
    _wait(runner, 1)
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert seen["argv"][:2] == ["-p", RESUME_INSTRUCTION] and seen["argv"][seen["argv"].index("--resume") + 1] == run.session_id
    assert seen["brief"] == "Ajoute un test."  # la session a déjà le brief et l'échange : seul le message part
    assert len(runner.runs) == 1 and [p["next"] for p in run.passages] == ["réponse", "message"]
    assert run.passages[-1]["answer"] == "Ajoute un test." and ("message", "Ajoute un test.") in runner.log(run)
    run.status = "en cours"
    assert not runner.say(1, "x").ok  # il travaille : on attend


def test_without_a_session_the_message_restarts_from_the_brief(repo, fake_claude, tmp_path, monkeypatch):
    """Pas de session à reprendre : l'agent repart du brief, avec son compte rendu et le message. Un agent en erreur se
    reprend aussi par un message, et sa relance renvoie le message avec le brief."""
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    run = runner.get(1)
    assert run.status == "terminé" and not run.session_id
    monkeypatch.setenv("FAKE_MODE", "fail")
    assert runner.say(1, "Ajoute un test.").ok
    _wait(runner, 1)
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert "--resume" not in seen["argv"] and seen["argv"][:2] == ["-p", INSTRUCTION] and seen["brief"].startswith("Brief relu")
    assert "<echange_precedent>" in seen["brief"] and "mapping.py:12" in seen["brief"] and "<suite>\nAjoute un test." in seen["brief"]
    assert run.status == "échec" and runner.can_say(run)
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert runner.relaunch(1).ok
    _wait(runner, 1)
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert run.status == "terminé" and seen["brief"].startswith("Brief relu") and "<suite>\nAjoute un test." in seen["brief"]
    assert [p["next"] for p in run.passages] == ["message", "relance"]


def test_any_agent_ended_in_error_can_be_relaunched_with_the_same_brief(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "fail")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief relu")
    _wait(runner, 1)
    monkeypatch.setenv("FAKE_MODE", "ok")
    worktree = runner.get(1).worktree
    result = runner.relaunch(1)
    assert result.ok and "Agent #1 relancé" in result.message
    _wait(runner, 1)
    run = runner.get(1)
    assert len(runner.runs) == 1 and run.worktree == worktree and run.status == "terminé" and run.resume == ""
    seen = json.loads((Path(run.worktree) / "argv.json").read_text())
    assert seen["brief"] == "Brief relu" and "--resume" not in seen["argv"]
    assert not runner.relaunch(1).ok and not runner.relaunch(99).ok  # terminé, puis inconnu


@pytest.mark.parametrize("status", ["arrêté", "délai dépassé", "interrompu"])
def test_every_error_status_is_relaunchable(tmp_path, status):
    runner = ClaudeRunner(tmp_path, tmp_path / "agents")
    runner.problem = lambda: None
    runner._start = lambda run: None
    runner.runs.append(__import__("jarvis.sources.claude_runner", fromlist=["AgentRun"]).AgentRun(
        1, "acme", "Acme", "retour R-1", "fix-acme-r-1", "Brief", datetime(2026, 11, 18, 9), status))
    assert runner.relaunch(1).ok and len(runner.runs) == 1 and runner.get(1).prompt == "Brief" and runner.get(1).passages[0]["status"] == status


def test_each_question_is_listed_with_its_details():
    summary = ("Je n'ai rien modifié : choix métier.\n\n**Questions :**\n"
               "1. **Correctif au niveau client ou logiciel ?**\n   - client : seul ce client\n   - logiciel : tous les clients\n"
               "2) Faut-il un test de non-régression ?\n")
    assert split_questions(summary)[1] == ["Correctif au niveau client ou logiciel ?\n- client : seul ce client\n- logiciel : tous les clients",
                                     "Faut-il un test de non-régression ?"]
    assert split_questions("Questions :\n- Quelle date ?\n- Quel client ?")[1] == ["Quelle date ?", "Quel client ?"]


def test_without_a_questions_line_each_line_ending_with_a_question_mark_is_one():
    """Agents lancés avant la consigne « Questions : » (ex. l'agent n°1 de la VM)."""
    assert split_questions("Rien modifié.\n- Faut-il corriger côté client ?\nAutre point.\nEt la date ?")[1] == [
        "Faut-il corriger côté client ?", "Et la date ?"]
    assert split_questions("Cause : a.py:12. Tests verts.")[1] == []


def test_the_answer_pairs_each_question_with_its_answer():
    text = answer_text(["Client ou logiciel ?", "Un test ?"], ["Client", ""], "Merci")
    assert text == "Question 1 : Client ou logiciel ?\nRéponse : Client\n\nQuestion 2 : Un test ?\nRéponse : (pas de réponse)\n\nPrécision : Merci"
    assert answer_text(["Q ?"], ["  "]) == ""  # rien de rempli : la relance est refusée
    assert answer_text(["Q ?"], [""], " Merci ") == "Précision : Merci"


def test_the_context_written_before_the_questions_is_kept_apart():
    summary = ("J'ai lu `mapping.py`.\nL'écart vient du code NAF.\n\nQuestions :\n"
               "1. Client ou logiciel ?\n   - **Contexte** : mapping.py:12\n   - **Options** :\n     - client : seul ce client\n"
               "     - logiciel : tous\n   - **Recommandation** : client\n2. Un test ?")
    intro, questions = split_questions(summary)
    assert intro == "J'ai lu `mapping.py`.\nL'écart vient du code NAF."
    assert questions[0] == ("Client ou logiciel ?\n- **Contexte** : mapping.py:12\n- **Options** :\n  - client : seul ce client\n"
                            "  - logiciel : tous\n- **Recommandation** : client")  # sous-liste gardée
    assert questions[1] == "Un test ?"
    assert split_questions("Rien modifié.\nCôté client ?\nFin.") == ("Rien modifié.\nFin.", ["Côté client ?"])


def _block(data) -> str:
    return f"J'ai lu `a.py`.\n\n<questions>\n{json.dumps(data, ensure_ascii=False)}\n</questions>"


def test_questions_given_as_json_come_with_their_options_and_recommendation():
    data = {"questions": [
        {"question": "Client ou logiciel ?", "contexte": "a.py:12", "options": [{"libelle": "client", "consequence": "un client"},
         {"libelle": "logiciel", "consequence": "tous"}, {"consequence": "sans libellé : ignorée"}], "recommandation": "logiciel",
         "pourquoi": "plus simple"},
        {"question": "Un test ?", "options": [{"libelle": "oui"}, {"libelle": "non"}], "recommandation": 1},
        {"contexte": "sans question : ignorée"}]}
    intro, questions = agent_questions(_block(data))
    assert intro == "J'ai lu `a.py`." and len(questions) == 2
    first, second = questions
    assert first.options == [("client", "un client"), ("logiciel", "tous")] and first.recommended == 2 and first.why == "plus simple"
    assert str(first) == "Client ou logiciel ?\na.py:12" and second.recommended == 1 and second.options[0] == ("oui", "")
    assert report_of(_block(data)) == "J'ai lu `a.py`."
    fenced = _block(data).replace("<questions>\n", "<questions>\n```json\n").replace("\n</questions>", "\n```\n</questions>")
    assert len(agent_questions(fenced)[1]) == 2  # bloc entouré de ``` : lu quand même


def test_an_invalid_or_missing_json_block_falls_back_to_the_text():
    broken = "Rien modifié.\nQuestions :\n1. Côté client ?\n<questions>{pas du json</questions>"
    intro, questions = agent_questions(broken)
    assert intro == "Rien modifié." and [q.text for q in questions] == ["Côté client ?"] and not questions[0].options
    assert agent_questions(_block({"questions": []}))[1] == []  # bloc vide et aucune ligne en « ? » : pas de question
    assert agent_questions("Cause : a.py:1. Tests verts.") == ("Cause : a.py:1. Tests verts.", [])


def test_the_chosen_option_and_the_free_text_make_the_answer():
    from jarvis.sources.claude_runner import Question
    q = Question("Client ou logiciel ?", options=[("client", ""), ("logiciel", "")])
    assert chosen_answer(q, "2", "") == "option « logiciel »"
    assert chosen_answer(q, "1", " et ajoute un test ") == "option « client » · et ajoute un test"
    assert chosen_answer(q, "0", "autre chose") == "autre chose" and chosen_answer(q, "9", "") == chosen_answer(q, "x", "") == ""


def test_an_agent_that_only_gives_json_questions_waits_for_an_answer():
    from jarvis.sources.claude_runner import AgentRun
    run = AgentRun(1, "acme", "Acme", "retour R-1", "fix-acme-r-1", "x", datetime(2026, 11, 18, 9), "en cours",
                   summary=_block({"questions": [{"question": "Quelle date de bascule"}]}))  # sans « ? » : seul le JSON la signale
    assert final_status(run) == "question en attente" and run.report == "J'ai lu `a.py`."


def test_a_question_asked_as_a_heading_shows_without_its_markdown_and_takes_its_section():
    from jarvis.sources.claude_runner import agent_questions
    report = ("J'ai lu le ticket.\n\n## 1. Ce que j'ai vérifié\nLe transform lit la colonne.\n\n"
              "## 2. Blocage n°1 : quelle source ?\nDeux colonnes :\n- `a`\n- `b`\n\nLaquelle est la bonne ?\n\n"
              "## 3. Blocage n°2 : quel niveau de correctif ?\n**Recommandation** : le logiciel.\n\n## 4. Suite\nJe reprends ensuite.")
    intro, questions = agent_questions(report)
    assert [q.text for q in questions] == ["Blocage n°1 : quelle source ?", "Blocage n°2 : quel niveau de correctif ?"]  # ni « ## » ni numéro
    assert questions[0].detail == "Deux colonnes :\n- `a`\n- `b`\n\nLaquelle est la bonne ?"  # sa section, « ? » compris
    assert questions[1].detail == "**Recommandation** : le logiciel."
    assert "Blocage" not in intro and "## 1. Ce que j'ai vérifié" in intro and "## 4. Suite" in intro  # le reste fait le contexte
    block = '<questions>{"questions": [{"question": "## 3. Blocage n°2 : quel niveau ?", "options": [{"libelle": "Client"}]}]}</questions>'
    assert agent_questions("Compte rendu.\n" + block)[1][0].text == "Blocage n°2 : quel niveau ?"  # bloc JSON : même nettoyage
    assert [q.text for q in agent_questions("Contexte.\n1. Faut-il garder la colonne ?\n- **Et la date ?**")[1]] == ["Faut-il garder la colonne ?", "Et la date ?"]


def test_retour_branch_says_the_subject_without_numbers():
    """Branche d'un agent sur un retour : le sujet en clair, sans numéro ; même branche pour une reprise ; numéro en dernier recours."""
    from types import SimpleNamespace as S
    from jarvis.sources.claude_runner import AgentRun, retour_branch
    d = S(slug="presoa")
    r = S(id="23AA58", resource="", data_type="CED/GED", ligne="Factures multi version 2024 du salarié 200082222 et autres pièces")
    assert retour_branch(d, r) == "fix-presoa-ced-ged-factures-multi-version-du-salarie-et"
    assert len(retour_branch(d, S(id="X", resource="visit_histo", data_type="", ligne="mot " * 40))) <= 60
    assert retour_branch(d, S(id="R-9", resource="", data_type="", ligne="")) == "fix-presoa-r-9"  # rien de parlant
    older = AgentRun(1, "presoa", "Presoa", "retour 23AA58", "fix-presoa-23aa58", "x", datetime(2026, 11, 18, 9), "terminé")
    assert retour_branch(d, r, [older]) == "fix-presoa-23aa58"  # reprise : la branche déjà lancée
    other = AgentRun(2, "presoa", "Presoa", "retour 11BB22", retour_branch(d, r), "x", datetime(2026, 11, 18, 9), "terminé")
    assert retour_branch(d, r, [other]) == "fix-presoa-ced-ged-factures-multi-version-du-salarie-et-23aa58"


def test_a_finished_agent_is_archived_with_its_worktree_and_comes_back(repo, fake_claude, tmp_path):
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief")
    _wait(runner, 1)
    worktree = Path(runner.get(1).worktree)
    assert worktree.is_dir() and runner.archivable(runner.get(1))
    (worktree / "argv.json").unlink()  # trace du faux Claude : un fichier non suivi, git garderait le worktree
    result = runner.archive(1)
    assert result.ok and runner.get(1) is None and [r.id for r in runner.archived()] == [1]
    assert not worktree.exists() and "fix-acme-r-7" in _git(repo, "branch")  # worktree retiré, branche gardée
    assert runner.find(1).archived_at and not runner.archive(1).ok  # lisible, pas deux fois
    assert ClaudeRunner(repo, tmp_path / "agents").get(1) is None  # au redémarrage, il reste aux archives
    assert runner.unarchive(1).ok and runner.get(1).archived_at is None and runner.archived() == []


def test_an_agent_at_work_or_waiting_for_an_answer_is_not_archived(tmp_path):
    runner = ClaudeRunner(tmp_path, tmp_path / "agents")
    for n, status in ((1, "en cours"), (2, WAITING)):
        runner.runs.append(AgentRun(n, "acme", "Acme", f"retour R-{n}", f"fix-{n}", "x", datetime(2026, 11, 1, 9), status))
    assert not runner.archive(1).ok and not runner.archive(2).ok and len(runner.runs) == 2


def test_tidying_archives_old_agents_then_erases_old_logs_once_a_day(tmp_path):
    runner = ClaudeRunner(tmp_path, tmp_path / "agents", archive_days=30, log_days=90)
    now = datetime(2026, 11, 24, 9)
    for n, days in ((1, 100), (2, 40), (3, 2)):
        ended = now - timedelta(days=days)
        runner.runs.append(AgentRun(n, "acme", "Acme", f"retour R-{n}", f"fix-{n}", "x", ended, "terminé", ended_at=ended))
        runner.log_path(runner.runs[-1]).parent.mkdir(parents=True, exist_ok=True)
        runner.log_path(runner.runs[-1]).write_text("{}\n")
    runner.runs.append(AgentRun(4, "acme", "Acme", "retour R-4", "fix-4", "x", now - timedelta(days=60), WAITING,
                                ended_at=now - timedelta(days=60)))
    runner.tidy(now)
    assert [r.id for r in runner.runs] == [3, 4]  # récent, et celui qui attend ta réponse
    archived = {r.id: r for r in runner.archived()}
    assert set(archived) == {1, 2} and archived[1].log_removed and not archived[2].log_removed
    assert not runner.log_path(archived[1]).exists() and runner.log_path(archived[2]).exists()
    runner.runs[0].ended_at = now - timedelta(days=50)
    runner.tidy(now + timedelta(hours=2))
    assert len(runner.runs) == 2  # pas avant le lendemain
    runner.tidy(now + timedelta(days=1, hours=1))
    assert [r.id for r in runner.runs] == [4]


def test_the_order_chosen_in_a_column_is_kept(tmp_path):
    runner = ClaudeRunner(tmp_path, tmp_path / "agents")
    for n in (1, 2, 3):
        runner.runs.append(AgentRun(n, "acme", "Acme", f"retour R-{n}", f"fix-{n}", "x", datetime(2026, 11, 1, 9), "terminé"))
    runner.reorder([3, 1, 99])
    assert [(r.id, r.rank) for r in ClaudeRunner(tmp_path, tmp_path / "agents").runs] == [(1, 1), (2, None), (3, 0)]


def test_a_worktree_with_uncommitted_work_is_kept_when_archiving(repo, fake_claude, tmp_path):
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="Brief")
    _wait(runner, 1)
    worktree = Path(runner.get(1).worktree)
    result = runner.archive(1)  # argv.json, non suivi, est encore là
    assert result.ok and "Worktree gardé" in result.message and worktree.is_dir()


def test_an_agent_can_be_renamed_and_pinned_and_a_pinned_agent_is_never_tidied_away(tmp_path):
    runner = ClaudeRunner(tmp_path, tmp_path / "agents", archive_days=30)
    old = datetime(2026, 9, 1, 9)
    runner.runs.append(AgentRun(1, "acme", "Acme", "retour R-1", "fix-1", "x", old, "terminé", ended_at=old))
    runner.runs.append(AgentRun(2, "acme", "Acme", "retour R-2", "fix-2", "x", old, "terminé", ended_at=old))
    assert runner.rename(1, "  Champ   de vision\n manquant ").title == "Champ de vision manquant" and runner.get(1).name == "Champ de vision manquant"
    assert runner.rename(1, "x" * 300).title == "x" * 120 and runner.rename(1, "  ").name == "retour R-1"  # vide : le sujet
    assert runner.toggle_pin(1).pinned and runner.rename(99, "?") is None
    runner.tidy(datetime(2026, 11, 24, 9))
    assert [r.id for r in runner.runs] == [1]  # épinglé : reste ; l'autre, fini depuis plus de 30 jours, est archivé
    assert runner.rename(2, "Archivé renommé").title == "Archivé renommé" and runner.archived()[0].name == "Archivé renommé"
    assert ClaudeRunner(tmp_path, tmp_path / "agents").get(1).pinned  # gardé au redémarrage


# --- fiabilité : numéros, arrêts, process, sessions perdues, journaux abîmés ---------------------------------------------------

def _claude(tmp_path: Path, body: str) -> Path:
    """Un faux claude au comportement choisi : body, après la lecture du brief (brief) ; say écrit un évènement du journal."""
    script = tmp_path / "claude_fait_main.py"
    script.write_text("import json, os, signal, subprocess, sys, time\nbrief = sys.stdin.read()\n"
                      "def say(e): print(json.dumps(e, ensure_ascii=False), flush=True)\n" + body)
    launcher = tmp_path / "claude-fait-main"
    launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    launcher.chmod(0o755)
    return launcher


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


ECHO = "say({'type': 'result', 'subtype': 'success', 'session_id': 's1', 'result': brief})\n"


def test_an_archived_number_is_never_used_again(repo, tmp_path):
    """Le journal et les réparations se retrouvent par le numéro de l'agent : resservi, il écrasait le journal de l'archive."""
    runner = _runner(repo, _claude(tmp_path, ECHO), tmp_path)
    runner.launch_free("Première")
    _wait(runner, 1)
    assert runner.archive(1).ok
    assert runner.launch_free("Seconde").run_id == "2"
    _wait(runner, 2)
    assert "Première" in runner.log_path(runner.find(1)).read_text() and runner.find(1).subject == "Première"


def test_numbers_already_shared_by_two_agents_lose_nothing(tmp_path):
    """Historique d'avant : le numéro 1 suivi et aux archives. Rien n'est renuméroté ni perdu, et leur journal commun n'est
    pas effacé tant que l'agent récent en a besoin."""
    now, state = datetime(2026, 11, 24, 9), tmp_path / "agents"
    runner = instant_agents(ClaudeRunner(tmp_path, state))
    recent = AgentRun(1, FREE_KEY, "Libre", "Récent", "", "x", now, "terminé", ended_at=now)
    old = AgentRun(1, FREE_KEY, "Libre", "Ancien", "", "x", now - timedelta(days=100), "terminé", ended_at=now - timedelta(days=100), archived_at=now)
    runner.runs = [recent]
    runner._save(), runner._save_archive([old])
    runner = instant_agents(ClaudeRunner(tmp_path, state))
    runner.log_path(recent).write_text("{}\n")
    runner.tidy(now, force=True)
    assert runner.log_path(recent).exists()
    refused = runner.unarchive(1)
    assert not refused.ok and "porte déjà le numéro 1" in refused.message
    assert [r.subject for r in runner.runs] == ["Récent"] and [r.subject for r in runner.archived()] == ["Ancien"]
    assert runner.launch_free("Suivant").run_id == "2"


def test_a_stopped_agent_that_succeeds_later_is_done(repo, fake_claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "slow")
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _until(lambda: runner._procs.get(1))
    assert runner.stop(1)
    _wait(runner, 1)
    assert runner.get(1).status == "arrêté"
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert runner.relaunch(1).ok
    _wait(runner, 1)
    assert runner.get(1).status == "terminé"


def test_an_agent_stopped_while_it_gets_ready_never_starts(repo, fake_claude, tmp_path, monkeypatch):
    runner, ready = _runner(repo, fake_claude, tmp_path), threading.Event()
    prepare = runner.prepare_worktree
    monkeypatch.setattr(runner, "prepare_worktree", lambda branch: (ready.wait(PATIENCE), prepare(branch))[1])
    runner.launch_retour(D, R, prompt="x")
    assert runner.get(1).status == "préparation" and runner.stop(1)
    ready.set()
    _wait(runner, 1)
    assert runner.get(1).status == "arrêté" and not (Path(runner.get(1).worktree) / "argv.json").exists()


def test_pages_open_when_claude_code_counted_no_token(monkeypatch):
    """Agent arrêté avant son premier tour (clé refusée, quota atteint) : Claude Code annonce 0 token partout. Sa page, son
    journal et le bilan de la page Agents s'ouvrent quand même, barres vides."""
    from fastapi.testclient import TestClient

    from jarvis import main

    run = AgentRun(1, "client-demo", "Client Démo", "retour R-01", "fix-r-01", "brief", datetime(2026, 11, 17, 9), "échec",
                   ended_at=datetime(2026, 11, 17, 9, 1))
    read_tokens(run, {"usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})
    assert run.tokens == 0
    monkeypatch.setattr(main.claude, "runs", [run])
    monkeypatch.setattr(main.claude, "archived", lambda: [])
    client = TestClient(main.app, raise_server_exceptions=False)
    for path in ("/agents/1", "/agents/1/journal", "/agents"):
        page = client.get(path)
        assert page.status_code == 200 and "<strong>0</strong> tokens au total" in page.text and 'style="width: 0%"' in page.text


def _asking(monkeypatch, tmp_path, category: str):
    """L'app avec une discussion ouverte pour client-demo, qui demande une commande dont l'autorisation déborde la demande."""
    from fastapi.testclient import TestClient

    from jarvis import main

    runner = instant_agents(ClaudeRunner(tmp_path, tmp_path / "agents"))
    runner.folders = lambda: [tmp_path]
    run = AgentRun(1, FREE_KEY, "Libre", "Agent", "", "x", datetime.now(), "en cours", about="client-demo", category=category)
    runner.runs = [run]
    runner.asks_dir(run).mkdir(parents=True)
    (runner.asks_dir(run) / "a1.json").write_text(json.dumps({
        "tool": "Bash", "input": {"command": "rm -f brouillon.txt"},
        "suggestions": [{"type": "addRules", "behavior": "allow", "rules": [{"toolName": "Bash", "ruleContent": "rm *"}]}]}))
    monkeypatch.setattr(main, "claude", runner)
    return TestClient(main.app), runner


def test_the_rule_kept_by_an_authorisation_is_shown_next_to_its_button(monkeypatch, tmp_path):
    """« Autoriser » retient une règle souvent plus large que la commande demandée : elle se lit avant de cliquer."""
    client, _ = _asking(monkeypatch, tmp_path, "création DAG")
    for page in ("/deploiements/client-demo/autorisations", "/claude/1/fil"):
        assert "<code>Bash(rm *)</code>" in client.get(page).text, page


@pytest.mark.parametrize("category", ["déblocage DAG", "réparation DAG"])
def test_what_repair_and_unblocking_agents_may_do_is_shown_and_can_be_forgotten(monkeypatch, tmp_path, category):
    client, runner = _asking(monkeypatch, tmp_path, category)
    runner._keep_for(category, False, ["Bash(uv lock *)", "Bash(git push *)"])
    pages = ["/deploiements/client-demo/carte/agent/1"] + (["/deploiements/client-demo/carte/reparations/tous"] if category == "réparation DAG" else [])
    for page in pages:
        text = client.get(page).text
        assert "Bash(uv lock *)" in text and f'name="sorte" value="{category}"' in text
        assert ("Bash(git push *)" in text) == (category == "déblocage DAG")  # une réparation ne reprend jamais cette règle
    client.post("/deploiements/client-demo/autorisations/oublier", data={"sorte": category})
    assert runner.kept(category)["rules"] == [] and "autorisations/oublier" not in client.get(pages[0]).text


def test_the_launch_card_shows_what_unblocking_agents_may_do(monkeypatch, tmp_path):
    from jarvis import main

    monkeypatch.setattr(main.claude, "kept_labels", lambda category, forbid=(): ["Bash(uv lock *)"] if category == "déblocage DAG" else [])
    page = main.templates.env.get_template("_cockpit_launch.html").render(
        d=D, ref="1", group=SimpleNamespace(to_inject=[]), by_groups=False, stack="snap", added=[], plan=SimpleNamespace(ordered=True), checks=SimpleNamespace(counts={}, problem="", lines=[], launchable=False, new=[], stuck={}),
        colors={}, at=datetime.now(), kept=main._kept("déblocage DAG"), kept_for="déblocage DAG")
    assert "Bash(uv lock *)" in page and 'hx-post="/deploiements/acme/autorisations/oublier"' in page


def test_no_agent_may_read_the_airflow_logs(repo, tmp_path):
    """Dans le clone de l'orchestrator : tout dossier logs. Ailleurs : logs/ et celui de l'orchestrator, mais pas un
    sous-dossier « logs » du code."""
    runner = ClaudeRunner(repo, tmp_path / "agents")

    def denied(**fields) -> list[str]:
        command = runner.build_command("", AgentRun(1, FREE_KEY, "Libre", "x", "", "x", datetime.now(), "en cours", **fields))
        rest = command[command.index("--disallowedTools") + 1:]
        return rest[:rest.index("--allowedTools")] if "--allowedTools" in rest else rest

    for category in ("discussion", "rapport DAG", "création DAG", "déblocage DAG"):
        assert denied(category=category) == ["Read(logs/**)", "Read(**/logs/**)"]
    assert denied(denied=["Read(logs/**)", "Bash(curl *)"], grants=["Bash(ls *)"]) == ["Read(logs/**)", "Read(**/logs/**)", "Bash(curl *)"]
    elsewhere = ["Read(logs/**)", f"Read(/{repo.resolve()}/logs/**)"]
    assert denied(workdir=str(tmp_path)) == elsewhere
    command = runner.build_command()  # agent sur une branche, dans son worktree
    at = command.index("--disallowedTools")
    end = command.index("--allowedTools")
    assert command[at + 1:end] == [*elsewhere, *BASE_DENIED]  # ni la base du client, ni Jarvis qui l'interroge


def test_a_discussion_whose_session_is_gone_starts_again_from_its_story(repo, tmp_path):
    """Claude Code efface ses anciennes sessions : --resume échouait alors à chaque message, sans fin."""
    runner = _runner(repo, _claude(tmp_path, """
if "--resume" in sys.argv:
    print("No conversation found with session ID: s1", file=sys.stderr)
    sys.exit(1)
""" + ECHO), tmp_path)
    runner.launch_free("Question de départ")
    _wait(runner, 1)
    run = runner.get(1)
    for again in (lambda: runner.relaunch(1), lambda: runner.say(1, "Un autre message")):
        run.session_id, run.summary = "s1", "Compte rendu utile"
        runner.say(1, "Message perdu")
        _wait(runner, 1)
        assert run.status == "échec" and "n'a plus la session" in run.summary and not run.session_id
        assert again().ok
        _wait(runner, 1)
        assert run.status == "terminé" and "Question de départ" in run.summary and "Compte rendu utile" in run.summary
        assert ("Message perdu" in run.summary) != ("Un autre message" in run.summary)


def test_the_branch_of_an_archived_agent_is_not_given_to_another_ticket(repo, tmp_path):
    class First(R):
        id, resource, ligne = "R-1", "visits", "Dates de visite fausses"

    class Second(R):
        id, resource, ligne = "R-2", "visits", "Dates de visite fausses"

    runner = instant_agents(ClaudeRunner(repo, tmp_path / "agents"))
    runner.launch_retour(D, First, prompt="x")
    first, second = runner.get(1).branch, runner.retour_branch(D, Second)
    assert runner.archive(1).ok and first != second
    assert runner.retour_branch(D, Second) == second and runner.retour_branch(D, First) == first


def test_an_agent_whose_worktree_was_deleted_by_hand_gets_a_new_one(repo, fake_claude, tmp_path):
    runner = _runner(repo, fake_claude, tmp_path)
    runner.launch_retour(D, R, prompt="x")
    _wait(runner, 1)
    shutil.rmtree(runner.get(1).worktree)
    assert runner.say(1, "Continue").ok
    _wait(runner, 1)
    assert runner.get(1).status == "terminé" and Path(runner.get(1).worktree).is_dir()


CHILD = """
child = subprocess.Popen(["sleep", "300"])
open(os.environ["PIDS"], "w").write(f"{os.getpid()} {child.pid}")
time.sleep(300)
"""


def _pids(path: Path) -> list[int]:
    _until(lambda: path.is_file() and len(path.read_text().split()) == 2)
    return [int(x) for x in path.read_text().split()]


@pytest.mark.parametrize("deaf", [False, True])
def test_stopping_an_agent_stops_what_it_launched(repo, tmp_path, monkeypatch, deaf):
    """deaf : claude n'obéit pas à SIGINT, son groupe est tué ; sinon il finit, et ce qu'il laisse derrière lui est arrêté."""
    monkeypatch.setenv("PIDS", str(tmp_path / "pids"))
    monkeypatch.setattr(ClaudeRunner._interrupt, "__defaults__", (1,))  # au lieu de 30 s
    runner = _runner(repo, _claude(tmp_path, ("signal.signal(signal.SIGINT, signal.SIG_IGN)\n" if deaf else "") + CHILD), tmp_path)
    runner.launch_free("x")
    claude, child = _pids(tmp_path / "pids")
    assert os.getpgid(claude) == claude == os.getpgid(child) == runner.get(1).pid
    runner.stop(1)
    _wait(runner, 1)
    assert runner.get(1).status == "arrêté" and runner.get(1).pid is None
    assert _until(lambda: not _alive(claude) and not _alive(child))


def test_agents_stop_with_jarvis_and_are_interrupted_at_the_next_start(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("PIDS", str(tmp_path / "pids"))
    runner = _runner(repo, _claude(tmp_path, CHILD), tmp_path)
    ended = []
    runner.on_end = ended.append
    runner.launch_free("x")
    pids = _pids(tmp_path / "pids")
    runner.shutdown()
    assert _until(lambda: not any(map(_alive, pids))) and not ended  # rien ne repart d'ici : le Jarvis suivant s'en charge
    run = _runner(repo, tmp_path / "claude", tmp_path).get(1)
    assert run.status == "interrompu" and run.summary == "Jarvis a redémarré pendant que l'agent travaillait."


def test_jarvis_stops_its_agents_before_it_restarts_in_place():
    """Fin de lifespan : le redémarrage remplace le process (os.exec), rien de ce qui le suit ne tourne."""
    import inspect

    from jarvis import main

    end = inspect.getsource(main.lifespan).partition("yield")[2]
    assert 0 < end.index("claude.shutdown()") < end.index("exec_if_requested()")


def _orphan(tmp_path: Path, **noted) -> tuple[subprocess.Popen, AgentRun]:
    """Un claude resté seul après la mort de Jarvis, et sa fiche relue par le Jarvis suivant ; noted : ce que la fiche dit d'autre."""
    script = tmp_path / "claude_seul.py"
    script.write_text("import time\ntime.sleep(300)\n")
    proc = subprocess.Popen([sys.executable, str(script)], start_new_session=True)
    fields = {"pid": proc.pid, "pid_at": datetime.now(), "jarvis_pid": os.getpid(), **noted}
    state = tmp_path / "agents"
    state.mkdir()
    write_json(state / "agents.json", [asdict(AgentRun(1, FREE_KEY, "Libre", "x", "", "x", datetime.now(), "en cours", **fields))], default=datetime.isoformat)
    return proc, ClaudeRunner(tmp_path, state).get(1)


def test_a_claude_left_alone_by_a_crash_is_stopped_at_the_next_start(tmp_path):
    proc, run = _orphan(tmp_path)
    assert proc.wait(PATIENCE) is not None and run.status == "interrompu" and "a été arrêté" in run.summary


@pytest.mark.parametrize("noted, said", [
    ({"pid_at": datetime(2026, 1, 1)}, "n'en est pas sûr"),  # numéro repris par un autre claude, le tien peut-être
    ({"jarvis_pid": None}, "n'en est pas sûr"),
    ({"jarvis_pid": "parent"}, "Un autre Jarvis encore ouvert"),
])
def test_a_process_that_may_not_be_ours_is_never_killed(tmp_path, monkeypatch, noted, said):
    if noted.get("jarvis_pid") == "parent":  # le Jarvis qui l'a lancé vit encore, et ce n'est pas celui qui charge la fiche
        real = os.getpid()
        noted = {"jarvis_pid": real}
        monkeypatch.setattr(claude_runner.os, "getpid", lambda: real + 1)
    elif "jarvis_pid" in noted:  # ps illisible
        monkeypatch.setattr(claude_runner, "process_of", lambda pid: None)
    proc, run = _orphan(tmp_path, **noted)
    try:
        assert proc.poll() is None and run.status == "interrompu" and said in run.summary and str(proc.pid if "sûr" in said else real) in run.summary
    finally:
        proc.kill()
        proc.wait()


def test_a_line_separator_inside_a_text_does_not_cut_the_result(repo, tmp_path):
    """U+2028 et U+0085 sont permis tels quels dans du JSON : str.splitlines y coupait la ligne du résultat."""
    runner = _runner(repo, _claude(tmp_path, "say({'type': 'result', 'subtype': 'success', 'session_id': 's1', 'result': 'un\\u2028deux\\x85trois'})\n"), tmp_path)
    runner.launch_free("x")
    _wait(runner, 1)
    assert runner.get(1).summary == "un\u2028deux\x85trois" and runner.get(1).session_id == "s1"


def test_an_unreadable_end_is_a_failure_not_an_agent_at_work_forever(repo, tmp_path):
    runner = _runner(repo, _claude(tmp_path, "say({'type': 'result', 'subtype': 'success', 'result': {'inattendu': 1}})\n"), tmp_path)
    runner.launch_free("x")
    _wait(runner, 1)
    assert runner.get(1).status == "échec" and "illisible" in runner.get(1).summary


def test_a_claude_no_longer_followed_is_stopped(repo, tmp_path, monkeypatch):
    """Une erreur pendant le suivi (ici, le fichier des notifications) ne laisse pas claude travailler sans que rien ne le dise."""
    monkeypatch.setenv("PIDS", str(tmp_path / "pids"))
    runner = _runner(repo, _claude(tmp_path, CHILD), tmp_path)

    def broken(run, proc):
        _pids(tmp_path / "pids")
        raise OSError("disque plein")

    monkeypatch.setattr(runner, "_wait", broken)
    runner.launch_free("x")
    _wait(runner, 1)
    assert runner.get(1).status == "échec" and not any(map(_alive, _pids(tmp_path / "pids")))


@pytest.mark.parametrize("content, kept", [("null", 0), ('{"id": 1}', 0), ("[1, GOOD]", 1), ('[{"id": 1}, GOOD]', 1)])
def test_a_damaged_history_never_stops_jarvis_and_keeps_the_good_agents(tmp_path, content, kept):
    good = json.dumps(asdict(AgentRun(7, "acme", "Acme", "s", "b", "x", datetime(2026, 11, 1), "terminé")), default=datetime.isoformat)
    (tmp_path / "agents.json").write_text(content.replace("GOOD", good))
    assert [r.id for r in ClaudeRunner(tmp_path, tmp_path).runs] == [7] * kept
    assert len(list(tmp_path.glob("agents.illisible-*"))) == 1  # l'original reste à côté
    ClaudeRunner(tmp_path, tmp_path)
    assert len(list(tmp_path.glob("agents.illisible-*"))) == 1


def test_an_authorisation_shows_everything_a_connector_would_send():
    ask = Ask("1", "mcp__messagerie__envoyer", {"content": "Bonjour", "channel": "equipe", "description": "Prévenir"})
    assert ask.target == "Prévenir" and '"channel": "equipe"' in ask.detail and "Bonjour" in ask.detail
    assert '"description": "Efface tout"' in Ask("1", "mcp__web", {"url": "https://exemple.test", "description": "Efface tout"}).detail
    assert "toutes les occurrences" in Ask("1", "Edit", {"file_path": "a.py", "old_string": "x", "new_string": "y", "replace_all": True}).diff[0].note
    assert [row.text for row in Ask("1", "Write", {"file_path": "a.py", "content": "une\ndeux"}).diff[0].rows] == ["une", "deux"]


def test_an_interrupted_agent_counts_its_work_not_the_night(tmp_path):
    began = datetime.now() - timedelta(days=3)
    runner = ClaudeRunner(tmp_path, tmp_path / "agents")
    for n in (1, 2):
        runner.runs.append(AgentRun(n, "acme", "Acme", f"s{n}", f"b{n}", "x", began, "en cours"))
    runner._save()
    runner.log_path(runner.get(1)).write_text("{}\n")
    last = (began + timedelta(minutes=10)).timestamp()
    os.utime(runner.log_path(runner.get(1)), (last, last))
    after = ClaudeRunner(tmp_path, tmp_path / "agents")
    assert round(after.get(1).duration.total_seconds()) == 600 and after.get(2).duration == timedelta()  # 2 : coupé avant d'écrire


def test_a_log_erased_then_written_again_is_erased_in_its_turn(repo, tmp_path):
    runner = _runner(repo, _claude(tmp_path, ECHO), tmp_path)
    runner.launch_free("x")
    _wait(runner, 1)
    run = runner.get(1)
    run.pinned, run.ended_at = True, run.ended_at - timedelta(days=100)
    runner.tidy(force=True)
    assert run.log_removed
    runner.say(1, "Suite")
    _wait(runner, 1)
    assert not run.log_removed and runner.log_path(run).exists()


def test_a_log_cut_in_the_middle_of_a_line_keeps_its_passages_apart(repo, tmp_path):
    runner = _runner(repo, _claude(tmp_path, "say({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'fait : ' + brief}]}})\n" + ECHO
                                   + "sys.stdout.write('{\"type\": \"sys')\n"), tmp_path)
    runner.launch_free("un")
    _wait(runner, 1)
    runner.say(1, "deux")
    _wait(runner, 1)
    run = runner.get(1)
    assert [[text for kind, text in t.steps if kind == "texte"] for t in thread(run, read_log(runner.log_path(run))) if t.role == "claude"] == [["fait : un"], ["fait : deux"]]


def test_bytes_that_are_not_text_do_not_shift_where_a_passage_starts(repo, tmp_path):
    runner = _runner(repo, _claude(tmp_path, """
if brief == "deux":
    sys.exit(1)
sys.stdout.buffer.write(b"\\xff" * 400 + b"\\n")
""" + ECHO), tmp_path)
    runner.launch_free("un")
    _wait(runner, 1)
    runner.say(1, "deux")
    _wait(runner, 1)
    assert runner.get(1).status == "échec" and runner.get(1).summary.startswith("Code de sortie 1")  # pas le compte rendu d'avant
