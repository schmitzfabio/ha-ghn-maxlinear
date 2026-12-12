#!/usr/bin/env node
// Vor dem Ausrollen (Vorlage aus deploy/ausrollen/ der Cockpit-Software, als .github/deploy/ci-gruen.mjs ins Repo kopieren): Der Commit
// braucht einen abgeschlossenen, grünen Lauf des CI-Workflows des Repos (CI_WORKFLOW). „Liegt auf main“ allein sagt nichts darüber, ob
// Tests, Build und die Prüfung der Abhängigkeiten für diesen Stand durchgelaufen sind.
//
//   node ci-gruen.mjs       prüft DEPLOY_SHA; Exit 1 mit Meldung, wenn es keinen grünen Lauf gibt, er noch läuft oder abgebrochen wurde
//
// Repos ohne CI-Workflow setzen CI_WORKFLOW=ohne: Dann warnt der Schritt nur (sichtbar im Lauf) und lässt das Ausrollen zu. Das ist eine
// bewusste Ausnahme, kein Standard (STANDARD.md).
//
// Es zählen nur Läufe, die genau diesen Commit geprüft haben (Push auf main, Zeitplan, Start von Hand). Läufe aus Pull Requests zählen
// nicht: Sie prüfen den zusammengeführten Stand, nicht den Commit. Ein grüner Lauf genügt, auch wenn ein späterer (z. B. der
// wöchentliche, der eine neue Lücke meldet) rot ist: So lässt sich ein Stand, der schon live ist, weiter neu bauen (Wartung).
//
// Umgebung: GITHUB_TOKEN (permissions: actions: read), GITHUB_REPOSITORY, GITHUB_API_URL (setzt GitHub), DEPLOY_SHA,
// CI_WORKFLOW (Dateiname des Workflows, Standard ci.yml; „ohne“ für Repos ohne CI).
// Ohne Abhängigkeiten, Node 18 oder neuer (fetch), wie deployment.mjs.

import { pathToFileURL } from 'node:url';

const env = process.env;

/** Auslöser, bei denen der Lauf genau den Commit prüft, an dem er hängt */
export const ZAEHLT = ['push', 'schedule', 'workflow_dispatch'];

const ZUSTAND = { queued: 'wartet auf den Runner', in_progress: 'läuft', waiting: 'wartet', requested: 'wartet', pending: 'wartet' };
const ERGEBNIS = { cancelled: 'abgebrochen', failure: 'fehlgeschlagen', timed_out: 'Zeit überschritten', skipped: 'übersprungen', startup_failure: 'nicht gestartet' };

const zeit = (l) => Date.parse(l.run_started_at || l.created_at || '') || 0;

/** Urteil über die Läufe des CI-Workflows zu einem Commit: { ok, text }. laeufe = workflow_runs der GitHub-API. */
export function urteil(laeufe, sha) {
  const kurz = String(sha).slice(0, 7);
  const alle = (laeufe || []).filter(l => l && l.head_sha === sha);
  const eigene = alle.filter(l => ZAEHLT.includes(l.event)).sort((a, b) => zeit(b) - zeit(a) || b.id - a.id);
  const gruen = eigene.find(l => l.status === 'completed' && l.conclusion === 'success');
  if (gruen) return { ok: true, text: `CI für ${kurz} ist grün: Lauf ${gruen.id} (${gruen.event}) ${gruen.html_url || ''}`.trim() };
  if (!eigene.length) {
    return {
      ok: false,
      text: (alle.length
        ? `Für ${kurz} gibt es nur CI-Läufe aus Pull Requests; die prüfen den zusammengeführten Stand, nicht diesen Commit.`
        : `Für ${kurz} gibt es keinen CI-Lauf.`) + ' Nicht ausgerollt. Einen Stand von main mit grüner CI ausrollen (in der Regel den Merge-Commit).',
    };
  }
  const l = eigene[0];
  const wo = l.html_url ? ` ${l.html_url}` : '';
  if (l.status !== 'completed') {
    return { ok: false, text: `CI für ${kurz} ist noch nicht fertig (Lauf ${l.id}: ${ZUSTAND[l.status] || l.status}). Nicht ausgerollt. Abwarten, dann erneut ausrollen.${wo}` };
  }
  return {
    ok: false,
    text: `CI für ${kurz} ist nicht grün (Lauf ${l.id}: ${ERGEBNIS[l.conclusion] || l.conclusion || 'ohne Ergebnis'}). Nicht ausgerollt. `
      + `Den Lauf neu starten (Re-run) und abwarten oder den Fehler beheben und den neuen Stand ausrollen.${wo}`,
  };
}

function abbruch(text) { console.error(`::error::${text}`); process.exit(1); }

/** Alle Läufe des Workflows zu einem Commit (die API liefert höchstens 100 je Seite) */
async function laeufeZu(sha) {
  if (!env.GITHUB_TOKEN) abbruch('GITHUB_TOKEN fehlt (im Schritt per env setzen).');
  if (!env.GITHUB_REPOSITORY) abbruch('GITHUB_REPOSITORY fehlt.');
  const api = `${(env.GITHUB_API_URL || 'https://api.github.com').replace(/\/+$/, '')}/repos/${env.GITHUB_REPOSITORY}`;
  const workflow = encodeURIComponent(env.CI_WORKFLOW || 'ci.yml');
  const laeufe = [];
  for (let seite = 1; seite <= 10; seite++) {
    const pfad = `/actions/workflows/${workflow}/runs?head_sha=${sha}&per_page=100&page=${seite}`;
    let r, text;
    try {
      r = await fetch(`${api}${pfad}`, {
        signal: AbortSignal.timeout(30_000),
        headers: { Accept: 'application/vnd.github+json', Authorization: `Bearer ${env.GITHUB_TOKEN}`, 'User-Agent': 'deploy' },
      });
      text = await r.text();
    } catch (e) {
      abbruch(`CI-Ergebnis nicht abrufbar (${e instanceof Error ? e.message : String(e)}). Nicht ausgerollt.`);
    }
    if (!r.ok) abbruch(`CI-Ergebnis nicht abrufbar: GitHub ${r.status} für ${pfad}: ${text.slice(0, 300)} (permissions: actions: read?). Nicht ausgerollt.`);
    let seiteLaeufe;
    try { seiteLaeufe = JSON.parse(text).workflow_runs; } catch { /* unten */ }
    if (!Array.isArray(seiteLaeufe)) abbruch('CI-Ergebnis nicht lesbar (Antwort von GitHub ohne workflow_runs). Nicht ausgerollt.');
    laeufe.push(...seiteLaeufe);
    if (seiteLaeufe.length < 100) break;
  }
  return laeufe;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  if (env.CI_WORKFLOW === 'ohne') {
    console.log('::warning::Repo ohne CI-Workflow (CI_WORKFLOW=ohne): ausgerollt wird ohne Prüfung, ob Tests und Build für diesen Stand grün sind.');
    process.exit(0);
  }
  const sha = env.DEPLOY_SHA;
  if (!/^[0-9a-f]{40}$/.test(sha || '')) abbruch('DEPLOY_SHA muss der volle Commit sein (git rev-parse HEAD).');
  const u = urteil(await laeufeZu(sha), sha);
  if (!u.ok) abbruch(u.text);
  console.log(u.text);
}
