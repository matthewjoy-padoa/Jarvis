"""La carte d'un agent : son échange complet, sa réponse suivie en direct, les requêtes que la personne seule lance en base, et le code
changé montré comme sur GitHub (code_diff, sql_proposals, review.changes)."""
import json
import os
import signal
import socket
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from test_cockpit import FICHE, in_cockpit

from jarvis import code_diff, dag_solution, main, rendu, sql_proposals, who_asks
from jarvis.sources import ActionResult
from jarvis.sources.claude_runner import BASE_DENIED, FREE_KEY, AgentRun, Ask
from jarvis.sources.review import changes

HX, PAGE = {"HX-Request": "true"}, {"HX-Request": "true", "Origin": "http://testserver"}
GIT = """abc1234 Corrige le mapping
diff --git a/src/clients/demo.py b/src/clients/demo.py
index 1..2 100644
--- a/src/clients/demo.py
+++ b/src/clients/demo.py
@@ -10,4 +10,4 @@ class Demo:
 MAP = {
--- ancien commentaire SQL
+++ nouveau commentaire SQL
     "A": "<b>",
 }
def5678 Autre commit
diff --git a/notes.txt b/notes.txt
new file mode 100644
--- /dev/null
+++ b/notes.txt
@@ -0,0 +1,2 @@
+un
+deux
"""
rows = lambda f: [(r.kind, r.old, r.new, r.text) for r in f.rows]


def test_a_commit_is_read_file_by_file_with_its_line_numbers():
    first, second = code_diff.parse(GIT)
    assert (first.path, second.path, second.note) == ("src/clients/demo.py", "notes.txt", "nouveau fichier")
    assert rows(first) == [("same", 10, 10, "MAP = {"), ("del", 11, None, "-- ancien commentaire SQL"), ("add", None, 11, "++ nouveau commentaire SQL"),
                           ("same", 12, 12, '    "A": "<b>",'), ("same", 13, 13, "}")]  # « --- » dans un morceau : une ligne retirée, pas un nom de fichier
    assert rows(second) == [("add", None, 1, "un"), ("add", None, 2, "deux")] and code_diff.summary([first, second]) == "2 fichiers, +3 −1"


def test_what_an_agent_writes_by_hand_is_read_as_well():
    bare, = code_diff.parse("- MAP = 1\n+ MAP = 2\n")  # ni en-tête, ni numéros
    assert bare.path == "" and [k for k, *_ in rows(bare)] == ["del", "add"]
    wrong, = code_diff.parse("--- a/a.py\n+++ b/a.py\n@@ ... @@\n x\n-y\n+z\n")
    assert wrong.path == "a.py" and rows(wrong) == [("same", None, None, "x"), ("del", None, None, "y"), ("add", None, None, "z")]
    two = code_diff.parse("--- a/a.py\n+++ b/a.py\n@@ -1,9 +1,9 @@\n-y\n+z\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-1\n+2\n")  # nombre de lignes faux
    assert [f.path for f in two] == ["a.py", "b.py"] and code_diff.parse("du texte\nsans diff") == [] == code_diff.parse("")


def test_it_is_shown_like_github_and_never_interpreted():
    html = str(code_diff.html(code_diff.parse(GIT)))
    assert "<span class='gh-path'>src/clients/demo.py</span>" in html and "data-n='11'" in html and "&lt;b&gt;" in html and "<b>\"" not in html
    assert "<mark class='gh-word-del'>-- ancien</mark> commentaire SQL" in html and str(code_diff.html([])) == ""
    long = str(code_diff.html([code_diff.between("x", "", "\n".join(map(str, range(code_diff.ROWS_MAX + 5))))]))
    assert "… 5 lignes de plus" in long and "<details class='gh-file'>" in long  # long : replié
    report = str(rendu.md("Voici :\n\n```diff\n-a = 1\n+a = 2\n```\n\n```python\n-x\n```"))
    assert "gh-del" in report and '<code class="language-python">-x' in report


def test_the_queries_of_a_report_are_set_apart_with_what_they_prove():
    text, found = sql_proposals.split("""Cause probable.

VÉRIFICATION : combien d'agents sans adhérent (attendu : plus de 0)
```sql
SELECT count(*) AS sans_adherent
FROM agent
```
- Et les visites :
  ```sql
  select 1
  ```
Fin.""")
    assert found == [{"title": "combien d'agents sans adhérent (attendu : plus de 0)", "sql": "SELECT count(*) AS sans_adherent\nFROM agent"},
                     {"title": "Et les visites", "sql": "select 1"}]
    assert "SELECT" not in text and "Requête 1, à lancer plus bas" in text and text.endswith("Fin.") and sql_proposals.split(None) == ("", [])
    assert "ne les lances pas" in sql_proposals.ASK and "```sql" in dag_solution.brief(main._get("client-demo"), [])


@pytest.fixture
def agent(demo_today, monkeypatch, tmp_path):
    """Une discussion finie sur client-demo, avec son journal ; `log(…)` y écrit des évènements de Claude Code."""
    now = datetime.now()
    run = AgentRun(id=9, slug=FREE_KEY, client="Libre", subject="solution", branch="", prompt="Trouve la cause", started_at=now - timedelta(minutes=9), status="terminé",
                   ended_at=now - timedelta(minutes=2), about="client-demo", category=dag_solution.CATEGORY, worktree="/clone",
                   summary="Deuxième réponse.\n\nVÉRIFICATION : lignes vides\n```sql\nSELECT count(*) FROM t\n```",
                   passages=[{"summary": "Première réponse.", "status": "terminé", "next": "message", "answer": "Et les vides ?"}])
    path = tmp_path / "9.jsonl"
    monkeypatch.setattr(main.claude, "runs", [run])
    monkeypatch.setattr(main.claude, "log_path", lambda r: path)
    monkeypatch.setattr(main.claude, "pending", lambda r: [])

    def log(*events):
        path.write_text("\n".join(json.dumps(e) for e in events))
    log()
    return SimpleNamespace(run=run, log=log, c=in_cockpit(), path=path, card=lambda: in_cockpit().get(f"{FICHE}/carte/agent/9", headers=HX).text)


def used(i, name, result=None, error=False, **args):
    return [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": i, "name": name, "input": args}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": i, "is_error": error, "content": "ok"}]}, "tool_use_result": result}]


def test_the_card_gives_access_to_the_whole_exchange(agent):
    card = agent.card()
    assert "Historique de l'échange" in card and "· 2 passages" in card and f'hx-get="{FICHE}/agents/9/historique"' in card and "Première réponse" not in card
    talk = agent.c.get(f"{FICHE}/agents/9/historique").text
    assert [talk.index(x) for x in ("Trouve la cause", "Première réponse.", "Et les vides ?", "Deuxième réponse.")] == sorted(talk.index(x) for x in ("Trouve la cause", "Première réponse.", "Et les vides ?", "Deuxième réponse."))
    for path in ("historique", "modifications", "direct"):
        assert agent.c.get(f"/deploiements/client-exemple/agents/9/{path}").status_code == 404  # l'agent d'un autre client


def test_only_a_click_in_jarvis_runs_a_query_and_nothing_keeps_its_result(agent, monkeypatch, tmp_path):
    card = agent.card()
    assert "Lancer en base" in card and "SELECT count(*) FROM t</textarea>" in card and "1. lignes vides" in card and "Demander une requête" not in card
    asked = []
    monkeypatch.setattr(main.client_config, "load", lambda slug: SimpleNamespace(slug=slug))
    monkeypatch.setattr(main.airflow, "source_database", lambda customer: "demo_2026")
    monkeypatch.setattr(main.databases, "ask", lambda config, base_of, sql: asked.append((base_of(), sql)) or main.client_db.Answer("", ("n",), (("91827364",),)))
    url = f"{FICHE}/agents/9/requete"
    assert agent.c.post(url, data={"sql": "SELECT 1"}).status_code == 403 and not asked  # un script, un agent
    shown = agent.c.post(url, data={"sql": "SELECT 1"}, headers=PAGE)
    assert "91827364" in shown.text and shown.headers["cache-control"] == "no-store" and asked == [("demo_2026", "SELECT 1")]
    assert "91827364" not in agent.card() + agent.c.get(f"{FICHE}/agents/9/historique").text + agent.path.read_text()


def test_no_agent_about_a_client_may_reach_the_base_or_jarvis(agent):
    """À chaque passage, y compris pour une discussion lancée avant cette règle et relancée par un message."""
    denied = lambda run: main.claude.build_command("", run)
    agent.run.grants = ["Bash(curl *)"]
    assert set(BASE_DENIED) <= set(denied(agent.run)) and {"Bash(psql *)", "Bash(curl *)"} <= set(BASE_DENIED)
    assert "Bash(psql *)" not in denied(replace(agent.run, about=""))  # une discussion libre n'est au sujet d'aucun client


def test_a_request_made_by_an_agent_is_recognised_whatever_it_claims(agent, monkeypatch):
    """Un vrai programme, connecté à un vrai port : l'en-tête d'origine n'y change rien."""
    held = "import socket, sys, time; s = socket.create_connection(('127.0.0.1', int(sys.argv[1]))); print(s.getsockname()[1], flush=True); time.sleep(30)"
    nested = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {held!r}, sys.argv[1]])"
    with socket.create_server(("127.0.0.1", 0)) as server:
        here = server.getsockname()[1]
        for code, mark, known, expected in ((held, "", False, False), (held, "7", False, True), (nested, "7", False, True), (nested, "", True, True)):
            proc = subprocess.Popen([sys.executable, "-c", code, str(here)], stdout=subprocess.PIPE, text=True, start_new_session=True,
                                    env={**os.environ, **({who_asks.MARK: mark} if mark else {})})
            try:
                port = int(proc.stdout.readline())
                assert who_asks.an_agent(port, here, {proc.pid} if known else set()) is expected
            finally:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    monkeypatch.setattr(main.who_asks, "an_agent", lambda *a: True)
    monkeypatch.setattr(main.databases, "ask", lambda *a: pytest.fail("la base ne doit pas être interrogée"))
    assert agent.c.post(f"{FICHE}/agents/9/requete", data={"sql": "SELECT 1"}, headers=PAGE).status_code == 403


def test_a_very_long_change_never_freezes_the_page():
    start = time.monotonic()
    files = [code_diff.between("x", "a\n" * 6000, "a\nb\n" * 5000), code_diff.between("y", "},\n" * 490, "},\n1\n" * 250)]
    assert code_diff.html(files) and time.monotonic() - start < 5 and files[0].count("del") == 6000


def test_the_code_it_changed_comes_from_its_own_edits_only(agent, tmp_path):
    patch = [{"oldStart": 3, "oldLines": 2, "newStart": 3, "newLines": 2, "lines": [" a", "-b", "+c"]}]
    agent.log(*used("1", "Edit", {"structuredPatch": patch}, file_path="/clone/src/x.py", old_string="b", new_string="c"),
              *used("2", "Edit", None, file_path="/clone/src/x.py", old_string="d", new_string="e"),  # sans détail : d'après la demande
              *used("3", "Edit", None, error=True, file_path="/clone/src/refuse.py", old_string="d", new_string="e"),
              *used("4", "Write", {"structuredPatch": []}, file_path="/clone/neuf.py", content="un\ndeux"),
              *used("5", "Bash", None, command="ls"))
    files = changes(agent.run, agent.path)
    assert [(f.path, f.note) for f in files] == [("src/x.py", ""), ("neuf.py", "nouveau fichier")]
    assert rows(files[0]) == [("same", 3, 3, "a"), ("del", 4, None, "b"), ("add", None, 4, "c"), ("del", None, None, "d"), ("add", None, None, "e")]
    shown = agent.c.get(f"{FICHE}/agents/9/modifications").text
    assert "Modifications du code" in shown and "2 fichiers, +4 −2" in shown and "refuse.py" not in shown
    agent.log()
    assert not agent.c.get(f"{FICHE}/agents/9/modifications").text.strip()  # rien changé : rien d'affiché
    asked = Ask("a", "Edit", {"file_path": "x.py", "old_string": "a = 1", "new_string": "a = 2"})
    assert rows(asked.diff[0]) == [("del", None, None, "a = 1"), ("add", None, None, "a = 2")] and Ask("b", "Bash", {"command": "ls"}).diff == []


def test_an_answer_is_followed_in_the_card_without_closing_it(agent, monkeypatch):
    def say(run_id, message):
        agent.run.passages.append({"summary": agent.run.summary, "status": "terminé", "next": "message", "answer": message})
        agent.run.status, agent.run.summary, agent.run.ended_at = "en cours", "", None
        return ActionResult(True, "reparti", simulated=False, run_id="9")
    monkeypatch.setattr(main.claude, "say", say)
    sent = agent.c.post(f"{FICHE}/agents/9/message", data={"message": "Et pour 2025 ?"}, headers=HX)
    assert sent.headers["HX-Retarget"] == "closest .ck-card" and sent.headers["HX-Reswap"] == "outerHTML show:top"
    assert "Il travaille…" in sent.text and "Et pour 2025 ?" in sent.text and f'hx-get="{FICHE}/agents/9/direct?besoin="' in sent.text and "Lui écrire" not in sent.text
    agent.log({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "1", "name": "Read", "input": {"file_path": "/clone/a.py"}}, {"type": "text", "text": "Je regarde 2025."}]}})
    live = agent.c.get(f"{FICHE}/agents/9/direct", headers=HX)
    assert "Je regarde 2025." in live.text and "1 action" in live.text and "HX-Retarget" not in live.headers
    monkeypatch.setattr(main.claude, "pending", lambda r: [Ask("a", "Edit", {"file_path": "x"})])  # il a besoin de toi : la carte entière revient
    assert agent.c.get(f"{FICHE}/agents/9/direct", headers=HX).headers["HX-Retarget"] == "closest .ck-card"
    monkeypatch.setattr(main.claude, "pending", lambda r: [])
    agent.run.status, agent.run.summary, agent.run.ended_at = "terminé", "En 2025 aussi.", datetime.now()
    done = agent.c.get(f"{FICHE}/agents/9/direct", headers=HX)
    assert done.headers["HX-Retarget"] == "closest .ck-card" and "En 2025 aussi." in done.text and "Lui écrire" in done.text and "ck-live" not in done.text


def test_a_refused_message_stays_next_to_the_field(agent, monkeypatch):
    monkeypatch.setattr(main.claude, "say", lambda *a: ActionResult(False, "Écris ton message avant de l'envoyer.", simulated=False))
    answer = agent.c.post(f"{FICHE}/agents/9/message", data={"message": " "}, headers=HX)
    assert "HX-Retarget" not in answer.headers and "Écris ton message" in answer.text
