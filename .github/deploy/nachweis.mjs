#!/usr/bin/env node
// Prüft den Nachweis der Freigabe, bevor der Deploy-Workflow irgendetwas anderes tut. Wer Workflows starten darf, aber keine Freigabe
// hat, kann damit nichts veröffentlichen. Der Nachweis ist mit einem privaten Schlüssel signiert, der nie in diesem Repo oder bei GitHub
// liegt; hier steht nur der öffentliche Teil (freigabe.pub, daneben).
//
//   node nachweis.mjs       Exit 0, wenn der Nachweis gilt; sonst Exit 1 mit dem Grund
//
// Format (Eingabe „nachweis“): ausrollen|<owner/repo klein>|<sha>|<Freigabe>|<Ablauf, Unix-Sekunden>|<Kopf>|<Workflow-Datei>|<Signatur base64>
// Signiert (ed25519) ist alles vor dem letzten „|“. Der Nachweis gilt nur
//   - für dieses Repo und den Commit aus der Eingabe „sha“,
//   - wenn der Hauptzweig beim Start auf dem freigegebenen Kopf stand (GITHUB_SHA),
//   - für genau diese Workflow-Datei auf dem Hauptzweig,
//   - bis zu seinem Ablauf. Ein später wiederholter Lauf (Re-run) prüft neu und scheitert dann.
//
// Gelesen wird die Ereignisdatei des Runners, nicht env oder Argumente: So steht der Nachweis nicht im öffentlichen Protokoll des Laufs und
// keine Eingabe gelangt in einen Shell-Befehl. Meldungen geben deshalb auch keine Werte aus den Eingaben wieder.
// Ohne Abhängigkeiten, Node 18 oder neuer.

import crypto from 'node:crypto';
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';

const SHA = /^[0-9a-f]{40}$/;
const klein = (s) => String(s ?? '').toLowerCase();

/**
 * Grund der Ablehnung oder null, wenn der Nachweis gilt.
 * ereignis: Inhalt von GITHUB_EVENT_PATH, env: Umgebung des Runners, schluessel: öffentlicher Schlüssel (PEM), jetzt: Unix-Sekunden
 */
export function ablehnung(ereignis, env, schluessel, jetzt) {
  const zweig = ereignis?.repository?.default_branch;
  if (env.GITHUB_EVENT_NAME !== 'workflow_dispatch') return 'Nur workflow_dispatch mit Nachweis der Freigabe.';
  if (!zweig || ereignis.ref !== `refs/heads/${zweig}` || env.GITHUB_REF !== ereignis.ref) return 'Nur vom Hauptzweig.';

  const { sha, nachweis } = ereignis.inputs ?? {};
  if (typeof nachweis !== 'string' || !nachweis) return 'Nachweis der Freigabe fehlt.';
  const teile = nachweis.split('|');
  if (teile.length !== 8) return 'Nachweis hat nicht das erwartete Format.';

  // Erst die Signatur: Alles danach vergleicht nur noch Angaben, die wirklich aus der Freigabe stammen
  const pub = crypto.createPublicKey(schluessel);
  if (pub.asymmetricKeyType !== 'ed25519') return 'Öffentlicher Schlüssel ist nicht ed25519.';
  const signatur = Buffer.from(teile[7], 'base64');
  if (!crypto.verify(null, Buffer.from(teile.slice(0, 7).join('|')), pub, signatur)) return 'Signatur des Nachweises ungültig.';

  const [art, repo, stand, , ablauf, kopf, workflow] = teile;
  const wir = klein(env.GITHUB_REPOSITORY);
  if (art !== 'ausrollen' || !wir || repo !== wir) return 'Nachweis gilt nicht für dieses Repo.';
  if (!SHA.test(stand) || stand !== sha) return 'Nachweis gilt nicht für diesen Stand.';
  if (!SHA.test(kopf) || kopf !== env.GITHUB_SHA) return 'Der Hauptzweig hat sich seit der Freigabe bewegt, neu freigeben.';
  if (!workflow || klein(env.GITHUB_WORKFLOW_REF) !== klein(`${wir}/.github/workflows/${workflow}@refs/heads/${zweig}`)) {
    return 'Nachweis gilt nicht für diese Workflow-Datei.';
  }
  if (!/^\d{1,12}$/.test(ablauf) || Number(ablauf) <= jetzt) return 'Nachweis abgelaufen, neu freigeben.';
  return null;
}

if (process.argv[1] && import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href) {
  let grund;
  try {
    grund = ablehnung(
      JSON.parse(fs.readFileSync(process.env.GITHUB_EVENT_PATH, 'utf8')),
      process.env,
      fs.readFileSync(new URL('./freigabe.pub', import.meta.url)),
      Math.floor(Date.now() / 1000),
    );
  } catch {
    grund = 'Nachweis nicht prüfbar (Ereignis oder Schlüssel nicht lesbar).';
  }
  if (grund) {
    console.error(`::error::${grund} Nichts veröffentlicht.`);
    process.exit(1);
  }
  console.log('Nachweis der Freigabe gültig.');
}
