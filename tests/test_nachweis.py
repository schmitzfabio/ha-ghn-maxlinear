"""Tests für den Nachweis der Freigabe (.github/deploy/nachweis.mjs) und seinen Platz in deploy.yml.

Das Skript läuft wie im Workflow als eigener Prozess, nur mit einem Schlüssel,
der für den Test erzeugt wird. Braucht node.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import shutil
import subprocess
import time

import pytest
import yaml

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_DEPLOY = _ROOT / ".github/deploy"
_WORKFLOW = (_ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
_STAND = "a" * 40
_KOPF = "b" * 40

# In der CI nie überspringen: Fehlt node dort, soll der Test scheitern.
pytestmark = pytest.mark.skipif(
    not shutil.which("node") and not os.environ.get("CI"), reason="node fehlt"
)

_SCHLUESSEL_JS = """
const c = require('crypto'), k = c.generateKeyPairSync('ed25519');
console.log(JSON.stringify([k.privateKey.export({type:'pkcs8',format:'pem'}), k.publicKey.export({type:'spki',format:'pem'})]));
"""
_SIGNIEREN_JS = """
const c = require('crypto'), [pem, daten] = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(c.sign(null, Buffer.from(daten), pem).toString('base64'));
"""


def _node(js: str, eingabe: str = "") -> str:
    return subprocess.run(
        ["node", "-e", js], input=eingabe, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(name="schluessel", scope="module")
def schluessel_fixture():
    """(privat, öffentlich) der Freigabe-Stelle in diesen Tests."""
    return json.loads(_node(_SCHLUESSEL_JS))


def _nachweis(privat: str, **felder) -> str:
    f = {
        "art": "ausrollen",
        "repo": "o/r",
        "stand": _STAND,
        "freigabe": "7",
        "ablauf": str(int(time.time()) + 600),
        "kopf": _KOPF,
        "workflow": "deploy.yml",
        **felder,
    }
    daten = "|".join(f.values())
    return f"{daten}|{_node(_SIGNIEREN_JS, json.dumps([privat, daten]))}"


@pytest.fixture(name="pruefen")
def pruefen_fixture(tmp_path, schluessel):
    """Führt nachweis.mjs mit dem Test-Schlüssel aus."""
    shutil.copy(_DEPLOY / "nachweis.mjs", tmp_path)
    (tmp_path / "freigabe.pub").write_text(schluessel[1], encoding="utf-8")

    def lauf(nachweis=None, *, sha=_STAND, ref="refs/heads/main", ereignis=None, **env):
        inputs = {"sha": sha}
        if nachweis is not None:
            inputs["nachweis"] = nachweis
        datei = tmp_path / "event.json"
        inhalt = {"ref": ref, "inputs": inputs, "repository": {"default_branch": "main"}}
        datei.write_text(json.dumps(inhalt) if ereignis is None else ereignis, encoding="utf-8")
        return subprocess.run(
            ["node", str(tmp_path / "nachweis.mjs")],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "GITHUB_EVENT_PATH": str(datei),
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "GITHUB_REF": ref,
                "GITHUB_SHA": _KOPF,
                "GITHUB_REPOSITORY": "O/R",
                "GITHUB_WORKFLOW_REF": "O/R/.github/workflows/deploy.yml@refs/heads/main",
                **env,
            },
        )

    return lauf


def _abgelehnt(r: subprocess.CompletedProcess, grund: str) -> None:
    assert r.returncode == 1, r.stdout + r.stderr
    assert grund in r.stderr
    assert "gültig" not in r.stdout


def test_gueltig(pruefen, schluessel):
    nachweis = _nachweis(schluessel[0])
    r = pruefen(nachweis)

    assert r.returncode == 0, r.stdout + r.stderr
    # Das Protokoll ist öffentlich: weder Nachweis noch Signatur dürfen darin stehen
    assert nachweis.rsplit("|", 1)[1] not in r.stdout + r.stderr


@pytest.mark.parametrize("nachweis", [None, ""])
def test_fehlt(pruefen, nachweis):
    _abgelehnt(pruefen(nachweis), "fehlt")


@pytest.mark.parametrize("nachweis", ["x", "|" * 7, "|" * 8, "$(id)|`id`"])
def test_unsinn(pruefen, nachweis):
    assert pruefen(nachweis).returncode == 1


def test_format_mit_zusaetzlichem_feld(pruefen, schluessel):
    _abgelehnt(pruefen(_nachweis(schluessel[0], workflow="deploy.yml|x")), "Format")


def test_abgelaufen(pruefen, schluessel):
    _abgelehnt(pruefen(_nachweis(schluessel[0], ablauf=str(int(time.time()) - 1))), "abgelaufen")


@pytest.mark.parametrize("ablauf", ["", "nie", "-1", "1e99", "Infinity", "9" * 13])
def test_ablauf_unbrauchbar(pruefen, schluessel, ablauf):
    _abgelehnt(pruefen(_nachweis(schluessel[0], ablauf=ablauf)), "abgelaufen")


def test_ablauf_genau_jetzt(schluessel):
    """Mit fester Uhr: In der Sekunde des Ablaufs gilt der Nachweis nicht mehr."""
    js = """
      const [url, ereignis, env, pub] = JSON.parse(require('fs').readFileSync(0, 'utf8'));
      import(url).then(m => console.log(JSON.stringify([999, 1000].map(t => m.ablehnung(ereignis, env, pub, t)))));
    """
    ereignis = {
        "ref": "refs/heads/main",
        "inputs": {"sha": _STAND, "nachweis": _nachweis(schluessel[0], ablauf="1000")},
        "repository": {"default_branch": "main"},
    }
    env = {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": _KOPF,
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_WORKFLOW_REF": "o/r/.github/workflows/deploy.yml@refs/heads/main",
    }
    url = (_DEPLOY / "nachweis.mjs").as_uri()
    vorher, dann = json.loads(_node(js, json.dumps([url, ereignis, env, schluessel[1]])))
    assert vorher is None
    assert "abgelaufen" in dann


def test_ablauf_nachtraeglich_verlaengert(pruefen, schluessel):
    alt = str(int(time.time()) - 1)
    nachweis = _nachweis(schluessel[0], ablauf=alt).replace(alt, str(int(time.time()) + 600))
    _abgelehnt(pruefen(nachweis), "Signatur")


def test_fremder_schluessel(pruefen):
    _abgelehnt(pruefen(_nachweis(json.loads(_node(_SCHLUESSEL_JS))[0])), "Signatur")


@pytest.mark.parametrize("signatur", ["", "AAAA", base64.b64encode(bytes(64)).decode()])
def test_signatur_kaputt(pruefen, schluessel, signatur):
    daten = _nachweis(schluessel[0]).rsplit("|", 1)[0]
    _abgelehnt(pruefen(f"{daten}|{signatur}"), "Signatur")


@pytest.mark.parametrize(
    ("felder", "grund"),
    [
        ({"repo": "o/anderes"}, "Repo"),
        ({"art": "anderes"}, "Repo"),
        ({"stand": "c" * 40}, "Stand"),
        ({"kopf": "c" * 40}, "bewegt"),
        ({"workflow": "anderer.yml"}, "Workflow-Datei"),
        ({"workflow": ""}, "Workflow-Datei"),
    ],
)
def test_echt_signiert_aber_fuer_etwas_anderes(pruefen, schluessel, felder, grund):
    _abgelehnt(pruefen(_nachweis(schluessel[0], **felder)), grund)


def test_anderer_stand_gewuenscht(pruefen, schluessel):
    _abgelehnt(pruefen(_nachweis(schluessel[0]), sha="c" * 40), "Stand")


def test_kurzer_stand(pruefen, schluessel):
    _abgelehnt(pruefen(_nachweis(schluessel[0], stand="main"), sha="main"), "Stand")


@pytest.mark.parametrize("name", ["push", "pull_request", "pull_request_target", "schedule"])
def test_anderer_ausloeser(pruefen, schluessel, name):
    _abgelehnt(pruefen(_nachweis(schluessel[0]), GITHUB_EVENT_NAME=name), "workflow_dispatch")


def test_anderer_zweig(pruefen, schluessel):
    _abgelehnt(pruefen(_nachweis(schluessel[0]), ref="refs/heads/x"), "Hauptzweig")
    _abgelehnt(pruefen(_nachweis(schluessel[0]), GITHUB_REF="refs/heads/x"), "Hauptzweig")


def test_fork(pruefen, schluessel):
    r = pruefen(
        _nachweis(schluessel[0]),
        GITHUB_REPOSITORY="fremd/r",
        GITHUB_WORKFLOW_REF="fremd/r/.github/workflows/deploy.yml@refs/heads/main",
    )
    _abgelehnt(r, "Repo")


@pytest.mark.parametrize("ereignis", ["", "kein json", "null", "[]"])
def test_ereignis_unlesbar(pruefen, ereignis):
    assert pruefen(ereignis=ereignis).returncode == 1


def test_ohne_schluessel(pruefen, schluessel, tmp_path):
    (tmp_path / "freigabe.pub").unlink()
    _abgelehnt(pruefen(_nachweis(schluessel[0])), "nicht prüfbar")


def test_anderer_schluesseltyp(pruefen, schluessel, tmp_path):
    pem = _node(
        "console.log(require('crypto').generateKeyPairSync('ec', {namedCurve: 'P-256'})"
        ".publicKey.export({type:'spki',format:'pem'}))"
    )
    (tmp_path / "freigabe.pub").write_text(pem, encoding="utf-8")
    _abgelehnt(pruefen(_nachweis(schluessel[0])), "ed25519")


def test_nur_der_oeffentliche_schluessel_im_repo():
    text = (_DEPLOY / "freigabe.pub").read_text(encoding="utf-8")
    assert re.fullmatch(
        r"-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA[\w+/]{43}=\n-----END PUBLIC KEY-----\n", text
    )


# ---------- deploy.yml ----------

_YAML = yaml.safe_load(_WORKFLOW)
_JOB = _YAML["jobs"]["deploy"]


def test_einziger_ausloeser():
    # YAML 1.1 liest den Schlüssel „on“ als True
    assert list(_YAML[True]) == ["workflow_dispatch"]
    assert set(_YAML[True]["workflow_dispatch"]["inputs"]) == {"sha", "nachweis"}


def test_ein_job_auf_github_runner_mit_genau_diesen_rechten():
    assert list(_YAML["jobs"]) == ["deploy"]
    assert _JOB["runs-on"] == "ubuntu-latest"
    assert _JOB["if"] == "github.ref == 'refs/heads/main'"
    assert _YAML["permissions"] == {}
    assert _JOB["permissions"] == {"contents": "write", "deployments": "write", "actions": "read"}


def test_nachweis_steht_vor_allem_anderen():
    erst, dann = _JOB["steps"][:2]
    assert set(erst) == {"uses", "with"}
    assert erst["uses"].startswith("actions/checkout@")
    assert erst["with"] == {
        "ref": "${{ github.sha }}",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    assert dann == {
        "name": "Nachweis der Freigabe prüfen",
        "run": "node .github/deploy/nachweis.mjs",
    }


def test_kein_schritt_laeuft_nach_einer_ablehnung():
    """always() nur zusammen mit dem Deployment, das erst nach der Prüfung entsteht."""
    bedingungen = {s.get("name"): s["if"] for s in _JOB["steps"] if "if" in s}
    assert bedingungen == {"Ergebnis melden": "always() && steps.dep.outputs.id"}
    assert "continue-on-error" not in _WORKFLOW


def test_actions_auf_commit_festgeschrieben():
    for datei in (_ROOT / ".github/workflows").glob("*.yml"):
        for job in yaml.safe_load(datei.read_text(encoding="utf-8"))["jobs"].values():
            for ziel in [job.get("uses"), *(s.get("uses") for s in job.get("steps", []))]:
                assert ziel is None or re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", ziel), ziel


def test_eingaben_nie_im_befehl_und_nachweis_nie_im_protokoll():
    """Nur sha, nur über env. Alles aus env eines Schritts steht im öffentlichen Protokoll."""
    ausdruecke = re.findall(r"\$\{\{(.*?)\}\}", _WORKFLOW, re.S)
    assert [a.strip() for a in ausdruecke if re.search(r"inputs|event|toJSON", a, re.I)] == [
        "inputs.sha"
    ]
    assert [s["env"] for s in _JOB["steps"] if "inputs" in str(s)] == [
        {"WUNSCH": "${{ inputs.sha }}"}
    ]
