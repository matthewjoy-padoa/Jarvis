"""État des sources externes : Notion (jeton NOTION_TOKEN, lecture directe par l'app) et Slack (pas encore connecté)."""

from dataclasses import dataclass


@dataclass
class ExternalStatus:
    name: str
    connected: bool
    hint: str


def external_statuses(notion_token: bool = False) -> list[ExternalStatus]:
    if notion_token:
        hint = "Jeton enregistré : « Rafraîchir » lit Notion directement"
    else:
        hint = "Pas de jeton : crée une intégration dans Notion, puis renseigne NOTION_TOKEN dans Réglages"
    return [
        ExternalStatus("Notion", notion_token, hint),
        ExternalStatus("Slack", False, "Pas encore relié à Jarvis"),
    ]
