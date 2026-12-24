"""Commentaire écrit sur une carte Notion par Claude Code : seule la réponse de Notion dit qu'il est écrit."""
import json
import sys

import pytest

from jarvis.sources import notion_comment

PAGE, TEXT = "0" * 31 + "7", "Problème sur `demo`.\nÀ voir."
URL = f"https://www.notion.so/x-{PAGE}"


@pytest.fixture
def fake(tmp_path):
    def make(calls: str):
        path = tmp_path / "claude"
        path.write_text(f"#!{sys.executable}\nimport json, sys\ngiven = json.load(sys.stdin)\nargs = sys.argv\n"
                        "def call(given, ok=True, name=" + repr(notion_comment.TOOL) + "):\n"
                        "    print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'a', 'name': name, 'input': given}]}}))\n"
                        "    print(json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'a', 'is_error': not ok}]}}))\n" + calls)
        path.chmod(0o755)
        return str(path)
    return make


@pytest.mark.parametrize("calls, said", [
    ("call(given)", ""), ("call(given, ok=False)", "a refusé"), ("print('C\\'est écrit !')", "connecteur Notion"),
    ("call({**given, 'markdown': 'autre chose'})", "à l'identique"), ("call(given, name='autre_outil')", "connecteur Notion")])
def test_only_the_answer_of_notion_counts(fake, calls, said):
    found = notion_comment.write(fake(calls), URL, TEXT)
    assert said in found and bool(found) == bool(said)


def test_claude_can_only_comment():
    command = notion_comment.command("claude")
    assert command[command.index("--allowedTools") + 1:] == [notion_comment.TOOL] and command[command.index("--tools") + 1] == "ToolSearch"
    assert "illisible" in notion_comment.write("claude", "https://exemple.test/rien", TEXT)
    assert "ne se lance pas" in notion_comment.write("/absent/claude", URL, TEXT) and json.dumps(TEXT)
