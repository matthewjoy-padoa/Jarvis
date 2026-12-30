"""Une demande faite à Jarvis vient-elle d'un agent ? L'en-tête d'origine ne le dit pas : un script écrit celui qu'il veut.

On cherche donc le programme qui tient l'autre bout de la connexion. Un agent et tout ce qu'il lance portent MARK dans leur
environnement (claude_runner), et descendent de son process : l'un ou l'autre suffit. Un navigateur, ou le ssh qui transfère le port
depuis le Mac, n'ont ni l'un ni l'autre. Linux : /proc ; Mac : lsof et ps.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

MARK = "JARVIS_AGENT"
PROC = Path("/proc")
DEPTH = 40  # générations remontées au plus


def _run(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=5, check=False, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _holders(port: int, server_port: int) -> set[int]:
    """Les programmes qui tiennent le bout client (port) de cette connexion à Jarvis ; vide : aucun qu'on ait le droit de voir."""
    if not PROC.is_dir():
        found = _run("lsof", "-nP", f"-iTCP:{port}", "-sTCP:ESTABLISHED", "-Fpn").splitlines()
        pids, pid = set(), 0
        for line in found:
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and line.split("->")[0].endswith(f":{port}"):
                pids.add(pid)
        return pids
    inodes = set()
    for table in ("tcp", "tcp6"):
        try:
            rows = (PROC / "net" / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cells = row.split()
            if int(cells[1].rsplit(":", 1)[1], 16) == port and int(cells[2].rsplit(":", 1)[1], 16) == server_port:
                inodes.add(f"socket:[{cells[9]}]")
    pids = set()
    for folder in PROC.iterdir() if inodes else ():
        if folder.name.isdigit():
            try:
                if any(str(fd.readlink()) in inodes for fd in (folder / "fd").iterdir()):
                    pids.add(int(folder.name))
            except OSError:  # fini entre-temps, ou à quelqu'un d'autre
                continue
    return pids


def _marked(pid: int) -> bool:
    if PROC.is_dir():
        try:
            return any(x.startswith(f"{MARK}=".encode()) for x in (PROC / str(pid) / "environ").read_bytes().split(b"\0"))
        except OSError:
            return False
    return f" {MARK}=" in _run("ps", "eww", "-o", "command=", "-p", str(pid))


def _parent(pid: int) -> int:
    if PROC.is_dir():
        try:
            return int((PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return 0
    return int(_run("ps", "-o", "ppid=", "-p", str(pid)).strip() or 0)


def an_agent(port: int, server_port: int, agents: set[int]) -> bool:
    """La demande arrivée de ce port vient d'un agent, ou d'un programme qu'il a lancé. agents : les process des agents en cours."""
    for pid in _holders(port, server_port):
        for _ in range(DEPTH):
            if pid <= 1:
                break
            if pid in agents or _marked(pid):
                return True
            pid = _parent(pid)
    return False
