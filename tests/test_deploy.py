"""Tests für die Schritte „Ausrollen“ und „Ergebnis melden“ in .github/workflows/deploy.yml.

Führt den Text der Schritte wirklich aus (wie GitHub mit bash -e), GitHub
selbst ist ein kleiner Server auf diesem Rechner. Braucht node.
"""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import re
import shutil
import subprocess
import threading

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_WORKFLOW = (_ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
_SHA = "a" * 40

# In der CI nie überspringen: Fehlt node dort, soll der Test scheitern.
pytestmark = pytest.mark.skipif(
    not shutil.which("node") and not os.environ.get("CI"), reason="node fehlt"
)


def _befehl(name: str) -> str:
    """Die eine run-Zeile eines Schritts."""
    treffer = re.search(
        rf"^      - name: {re.escape(name)}\n(?:        .*\n)*?        run: (.+)$",
        _WORKFLOW,
        re.M,
    )
    assert treffer, f"Schritt „{name}“ mit einzeiligem run fehlt"
    return treffer.group(1)


@pytest.fixture(name="github")
def github_fixture():
    """Startet die GitHub-Attrappe; `status` ist ihre Antwort auf jedes POST."""

    class Hub(http.server.BaseHTTPRequestHandler):
        def _antwort(self, code, inhalt):
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(inhalt).encode())

        def do_GET(self):
            self._antwort(404, {})

        def do_POST(self):
            laenge = int(self.headers["Content-Length"])
            self.server.post.append((self.path, json.loads(self.rfile.read(laenge))))
            self._antwort(self.server.status, {"html_url": "x"})

        def log_message(self, *_):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Hub) as hub:
        hub.post = []
        hub.status = 201
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        yield hub
        hub.shutdown()


def _lauf(github, befehl: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-e", "-c", befehl],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "GITHUB_API_URL": f"http://127.0.0.1:{github.server_port}",
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "1",
            "GITHUB_TOKEN": "t",
            "DEPLOY_SHA": _SHA,
            **env,
        },
    )


def _status(github) -> tuple[str, str]:
    pfad, inhalt = github.post[-1]
    assert pfad == "/repos/o/r/deployments/7/statuses"
    return inhalt["state"], inhalt["description"]


def test_ausrollen_legt_release_an(github):
    r = _lauf(github, _befehl("Ausrollen (Tag und Release)"), RELEASE_TAG="v1.0.0", NICHTS_NEU="0")

    assert r.returncode == 0, r.stdout + r.stderr
    pfad, inhalt = github.post[-1]
    assert pfad == "/repos/o/r/releases"
    assert (inhalt["tag_name"], inhalt["target_commitish"]) == ("v1.0.0", _SHA)


def test_ausrollen_gescheitert_ist_ein_gewoehnlicher_fehlschlag(github):
    """Nie 3 oder 75: Die sind für Plan und Sperre reserviert."""
    github.status = 500
    r = _lauf(github, _befehl("Ausrollen (Tag und Release)"), RELEASE_TAG="v1.0.0", NICHTS_NEU="0")

    assert r.returncode == 1


@pytest.mark.parametrize(
    ("job", "erwartet"),
    [
        ("success", ("success", "live und geprüft")),
        ("failure", ("failure", "gescheitert")),
        ("cancelled", ("failure", "gescheitert")),
    ],
)
def test_ergebnis_melden(github, job, erwartet):
    befehl = _befehl("Ergebnis melden").replace("${{ steps.dep.outputs.id }}", "7")
    ausdruck = "${{ job.status == 'success' && 'success' || 'failure' }}"
    assert ausdruck in befehl
    befehl = befehl.replace(ausdruck, "success" if job == "success" else "failure")
    assert "${{" not in befehl

    r = _lauf(github, befehl)

    assert r.returncode == 0, r.stdout + r.stderr
    assert _status(github) == erwartet


@pytest.mark.parametrize(
    ("zustand", "text", "erwartet"),
    [
        ("plan", "", ("pending", "Plan liegt vor")),
        ("plan", "Nichts geändert.", ("pending", "Plan liegt vor: Nichts geändert.")),
        ("failure", "Vorübergehend: Sperre belegt", ("failure", "Vorübergehend: Sperre belegt")),
        ("failure", "", ("failure", "gescheitert")),
        ("success", "", ("success", "live und geprüft")),
        ("failure", "x" * 200, ("failure", "x" * 139 + "…")),
    ],
)
def test_deployment_ende_mit_text(github, zustand, text, erwartet):
    """Gemeinsamer Helfer deployment.mjs: Zustand und Text, wie sie bei GitHub ankommen."""
    r = _lauf(github, 'node .github/deploy/deployment.mjs ende 7 "$ZUSTAND" "$TEXT"', ZUSTAND=zustand, TEXT=text)

    assert r.returncode == 0, r.stdout + r.stderr
    assert _status(github) == erwartet


def test_deployment_unbekannter_zustand(github):
    r = _lauf(github, "node .github/deploy/deployment.mjs ende 7 inactive")

    assert r.returncode == 1
    assert not github.post
