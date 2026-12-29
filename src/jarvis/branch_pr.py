"""Une seule PR par branche de travail de l'orchestrator : tout ce que Jarvis y fait arrive en commits sur cette PR.

Après une réparation réussie (dag_repair.py) ou un DAG créé (dag_creation.py), Jarvis committe ce qui vient de lui, pousse
la branche et ouvre sa PR en brouillon si elle n'en a pas. Ce que la personne a en cours dans le clone n'est jamais commité
avec : dans un fichier modifié des deux côtés, seule la part de Jarvis entre dans le commit (part), et si les deux ne se
séparent pas, rien n'est commité et c'est dit. Ses modifications à elle partent par le bouton « Branche », qui les liste.

Garde-fous : jamais une branche principale, jamais de push forcé, une PR toujours en brouillon.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from jarvis.config import child_environment
from jarvis.dag_repair import blocked, branch as branch_of, git, uncommitted
from jarvis.safe_write import write_json
from jarvis.sources.claude_runner import PR_URL

GIT_TIMEOUT_S, NETWORK_TIMEOUT_S = 60, 120
Contents = dict[str, "bytes | None"]  # {fichier du dépôt: son contenu, None s'il n'existe pas}


class Refused(Exception):
    """Ce qui empêche de committer, de pousser ou d'ouvrir la PR, en une phrase à montrer."""


def _run(repo: Path, *command: str, stdin: bytes | None = None, timeout: int = GIT_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=repo, input=stdin if stdin is not None else b"", capture_output=True, timeout=timeout, check=False,
                              env={**child_environment(), "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"{command[0]} n'a pas répondu ({e.__class__.__name__})") from e


def _why(done: subprocess.CompletedProcess) -> str:
    """La ligne qui dit pourquoi une commande a échoué (les « hint: » de git ne le disent pas)."""
    lines = [line.strip() for line in done.stderr.decode(errors="replace").splitlines() if line.strip() and not line.startswith(("hint:", "To "))]
    return next((line for line in lines if re.search(r"rejected|error|fatal|refus", line, re.I)), lines[-1] if lines else f"code {done.returncode}")[:300]


def _git(repo: Path, *args: str, doing: str, stdin: bytes | None = None, timeout: int = GIT_TIMEOUT_S) -> bytes:
    done = _run(repo, "git", *args, stdin=stdin, timeout=timeout)
    if done.returncode != 0:
        raise Refused(f"{doing} : {_why(done)}")
    return done.stdout


def listed(repo: Path, folder: str) -> list[str]:
    """Fichiers de ce dossier du dépôt, nouveaux compris, sans ceux que git ignore."""
    return [f for f in git(repo, "ls-files", "-co", "--exclude-standard", "-z", "--", folder).split("\0") if f]


def read(repo: Path, files: "list[str] | set[str]") -> Contents:
    return {name: (repo / name).read_bytes() if (repo / name).is_file() else None for name in files}


def part(head: bytes | None, before: bytes | None, after: bytes, name: str) -> bytes:
    """Le contenu à committer : celui du dernier commit (head), plus ce que Jarvis a changé (before → after). Sans autre
    modification en cours (head = before), c'est after. Refused si les deux parts ne se séparent pas."""
    if head == before:
        return after
    if head is None or before is None:
        raise Refused(f"{name} n'est pas encore commité et porte aussi tes modifications")
    with tempfile.TemporaryDirectory() as folder:
        paths = [Path(folder) / n for n in ("commit", "avant", "apres")]
        for path, content in zip(paths, (head, before, after)):
            path.write_bytes(content)
        done = _run(Path(folder), "git", "merge-file", "-p", *map(str, paths))
    if done.returncode != 0:
        raise Refused(f"dans {name}, l'ajout touche les mêmes lignes que tes modifications en cours")
    return done.stdout


def _check_branch(repo: Path, branch: str) -> None:
    """Juste avant tout commit : jamais sur une branche principale, et seulement si le clone est encore sur la bonne."""
    if blocked(branch):
        raise Refused(f"rien n'est commité sur {branch or 'un clone sans branche'}")
    if branch_of(repo) != branch:
        raise Refused(f"le clone n'est plus sur {branch}")


def commit_part(repo: Path, branch: str, before: Contents, after: Contents, message: str) -> list[str]:
    """Committe ce que Jarvis a changé entre before et after, et rien d'autre : les fichiers du clone ne bougent pas, les
    modifications en cours y restent, non commitées. Renvoie les fichiers commités (aucun : rien n'avait changé)."""
    changed = {name: content for name, content in after.items() if content is not None and content != before.get(name)}
    if not changed:
        return []
    _check_branch(repo, branch)
    if _run(repo, "git", "diff", "--cached", "--quiet").returncode != 0:
        raise Refused("des fichiers sont déjà préparés pour un commit dans le clone (git add)")
    entries = {}
    for name, content in changed.items():
        listed = _git(repo, "ls-tree", "HEAD", "--", name, doing="lecture du dernier commit").decode().split()
        head = _git(repo, "cat-file", "blob", listed[2], doing="lecture du dernier commit") if listed else None
        wanted = part(head, before.get(name), content, name)
        if wanted == head:
            continue
        if name.endswith(".py"):
            try:
                ast.parse(wanted)
            except (SyntaxError, ValueError) as e:
                raise Refused(f"{name} ne se lit plus une fois séparé de tes modifications") from e
        blob = _git(repo, "hash-object", "-w", "--stdin", doing="préparation du commit", stdin=wanted).decode().strip()
        entries[name] = f"{listed[0] if listed else '100644'},{blob},{name}"
    if not entries:
        return []
    try:
        for entry in entries.values():
            _git(repo, "update-index", "--add", "--cacheinfo", entry, doing="préparation du commit")
        _git(repo, "commit", "-q", "-m", message, doing="commit impossible")
    except Refused:
        _run(repo, "git", "reset", "-q", "--", *entries)  # l'index comme avant ; les fichiers du clone n'ont pas bougé
        raise
    return sorted(entries)


def dirty(repo: Path) -> tuple[list[str], list[str]]:
    """Ce qui n'est pas commité dans le clone : (fichiers suivis modifiés ou supprimés, fichiers nouveaux)."""
    entries = uncommitted(repo)
    return sorted(f for code, f in entries if code != "??"), sorted(f for code, f in entries if code == "??")


def unpushed(repo: Path, branch: str) -> int:
    """Commits de la branche que GitHub n'a pas (d'après la dernière lecture du dépôt distant)."""
    return int(git(repo, "rev-list", "--count", f"refs/heads/{branch}", "--not", "--remotes=origin") or 0)


def commit_files(repo: Path, branch: str, files: list[str], message: str) -> None:
    """Committe ces fichiers tels qu'ils sont dans le clone (ceux que la personne a cochés), et eux seuls."""
    _check_branch(repo, branch)
    known, new = dirty(repo)
    if gone := [f for f in files if f not in known and f not in new]:
        raise Refused(f"{gone[0]} n'est plus modifié : rouvre le menu")
    added = [f for f in files if f in new]
    if added:
        _git(repo, "add", "--", *added, doing="ajout impossible")
    try:
        _git(repo, "commit", "-q", "-m", message, "--only", "--", *files, doing="commit impossible")
    except Refused:
        if added:
            _run(repo, "git", "reset", "-q", "--", *added)
        raise


def _open_pr(repo: Path, branch: str) -> str:
    """Adresse de la PR ouverte de cette branche ; "" si elle n'en a pas."""
    done = _run(repo, "gh", "pr", "list", "--head", branch, "--state", "open", "--json", "url", timeout=NETWORK_TIMEOUT_S)
    if done.returncode != 0:
        raise Refused(f"PR illisible sur GitHub : {_why(done)}")
    try:
        found = json.loads(done.stdout or b"[]")
    except ValueError as e:
        raise Refused("PR illisible sur GitHub") from e
    return found[0]["url"] if found else ""


BODY = """PR de la branche `{branch}`, ouverte et tenue à jour par Jarvis : les réparations de DAG et les DAGs créés y arrivent en commits.

À relire et à compléter avant de la sortir du brouillon."""


def publish(repo: Path, branch: str, customer: str) -> str:
    """Pousse la branche (jamais en force) et renvoie l'adresse de sa PR ouverte, créée en brouillon si elle n'en a pas."""
    if blocked(branch):
        raise Refused(f"rien n'est poussé sur {branch or 'un clone sans branche'}")
    ref = f"refs/heads/{branch}"
    _git(repo, "push", "origin", f"{ref}:{ref}", doing="push refusé", timeout=NETWORK_TIMEOUT_S)
    if url := _open_pr(repo, branch):
        return url
    done = _run(repo, "gh", "pr", "create", "--draft", "--head", branch, "--title", f"[FEAT]({customer}) {branch}" if customer else f"[FEAT] {branch}",
                "--body", BODY.format(branch=branch), timeout=NETWORK_TIMEOUT_S)
    found = PR_URL.findall(done.stdout.decode(errors="replace"))
    if done.returncode != 0 or not found:
        raise Refused(f"branche poussée, mais PR non créée : {_why(done)}")
    return found[-1]


class BranchPr:
    """La PR de chaque branche de travail, et ce qui a empêché de la tenir à jour. Gardé sur disque : {branche: {url, at,
    problem, clients}}. Un seul envoi à la fois."""

    def __init__(self, state_file: Path, repo):
        """repo() → dossier du clone de l'orchestrator, au moment de s'en servir."""
        self.state_file, self.repo = state_file, repo
        self._lock = threading.Lock()

    def _all(self) -> dict:
        try:
            found = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}

    def get(self, branch: str) -> dict:
        return self._all().get(branch) or {}

    def update(self, branch: str, slug: str, customer: str, commit=None) -> tuple[str, str]:
        """Fait le commit (commit(dossier), s'il y en a un), pousse et ouvre la PR au besoin : (son adresse, "") ou (l'adresse
        connue, ce qui l'a empêché). commit renvoie False quand il n'y avait rien à committer : rien n'est envoyé."""
        with self._lock:
            known, problem = self.get(branch), ""
            url = known.get("url", "")
            try:
                if commit and commit(self.repo()) is False:
                    return url, ""
                url = publish(self.repo(), branch, customer)
            except Refused as e:
                problem = str(e)
            clients = sorted({*known.get("clients", []), *([slug] if slug else [])})
            write_json(self.state_file, {**self._all(), branch: {"url": url, "at": datetime.now().isoformat(), "problem": problem, "clients": clients}})
            return url, problem

    def update_later(self, *args) -> None:
        """Comme update, sans attendre : ni GitHub ni git ne retardent la relance d'un DAG."""
        threading.Thread(target=self.update, args=args, name="jarvis-pr-branche", daemon=True).start()
