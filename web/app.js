'use strict';
// Oberfläche der easy-Heizung. Alle Regeln und Berechnungen macht der Server.
const TAGE = ['Sonntag', 'Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag'];
const VON_H = 5, STUNDEN = 19; // Balken zeigt 5 bis 24 Uhr
const $ = (s) => document.querySelector(s);
const esc = (t) => String(t).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const dt = (t) => new Date(t);
const zwei = (n) => String(n).padStart(2, '0');
const iso = (d) => `${d.getFullYear()}-${zwei(d.getMonth() + 1)}-${zwei(d.getDate())}T${zwei(d.getHours())}:${zwei(d.getMinutes())}`;
const plus = (t, min) => { const d = dt(t); d.setMinutes(d.getMinutes() + min); return iso(d); };
const uhr = (t) => t.slice(11, 16);
const datum = (t) => `${+t.slice(8, 10)}.${+t.slice(5, 7)}.`;
const tagName = (t) => TAGE[dt(t.slice(0, 10) + 'T12:00').getDay()];
const wann = (v) => `${tagName(v.von)}, ${datum(v.von)}, ${uhr(v.von)} bis ${uhr(v.bis)} Uhr`;
const grad = (t) => (t == null ? '–' : t.toFixed(1).replace('.', ',') + '\u00a0°C');

let S = null; // Stand vom Server
const U = { tab: 'plan', start: 0, tag: 0, raum: null, stunden: 24, verlauf: null, wahl: {}, absenk: {}, warte: {} };
let ED = null; // Heizzeit im Dialog

const schmal = () => innerWidth < 900;
const name = (id) => S.raeume.find((r) => r.id === id).name;
const gesperrt = (r) => S.einstellungen.gesperrt.includes(r);
const vorlauf = (r) => S.einstellungen.raum_vor[r] ?? S.einstellungen.vor;
const chip = (an, text, akt, daten = '') => `<button type="button" aria-pressed="${!!an}" data-akt="${akt}" ${daten}>${esc(text)}</button>`;
// neu: noch nicht eingetragen, heizt also frühestens ab jetzt
const heizText = (v, neu) => {
  if (!v.raeume.length) return 'Bitte Raum wählen';
  const raeume = v.raeume.filter((r) => !gesperrt(r));
  if (!raeume.length) return 'Raum vom Heizen ausgeschlossen';
  const beginn = raeume.map((r) => [plus(v.von, -vorlauf(r)), neu ? S.jetzt : v.ab?.[r] ?? ''].sort()[1]).sort()[0];
  return `Heizt ${neu && beginn === S.jetzt ? 'sofort' : uhr(beginn)} bis ${uhr(plus(v.bis, S.einstellungen.nach))} Uhr`;
};

// Nur neu zeichnen, was sich geändert hat, sonst flackert es und Antippen geht manchmal ins Leere.
function male(ziel, html) {
  const el = $(ziel);
  if (el.gemalt !== html) { el.innerHTML = html; el.gemalt = html; }
}
function melde(text) {
  const m = $('#meldung'); m.textContent = text; m.style.display = 'block';
  clearTimeout(melde.t); melde.t = setTimeout(() => { m.style.display = 'none'; }, 4000);
}
async function hole(pfad, daten) {
  const a = await fetch(pfad, daten ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(daten) } : { cache: 'no-store', signal: AbortSignal.timeout?.(8000) });
  if (a.status === 401) { pinFrage(); throw new Error('PIN nötig'); }
  const j = await a.json();
  if (!a.ok) throw new Error(j.fehler || 'Unbekannter Fehler');
  return j;
}
async function sende(pfad, daten, ok) {
  try { S = await hole(`${pfad}?ab=${U.start}`, daten); U.weg = false; if (!U.start) lege('stand', S); paket(true); if (ok) melde(ok); zeige(); nachsehen(); return true; } catch (f) { melde(f instanceof TypeError ? 'Keine Verbindung zum Heizungs-Rechner' : f.message); return false; }
}
// Dieses Gerät ist nicht angemeldet: nichts mehr zeigen, auch nichts Gemerktes.
function pinFrage() {
  if (U.pin) return;
  U.pin = true; S = null; U.raum = null;
  if ($('#dialog').open) $('#dialog').close();
  ['stand', 'plan', 'kurven'].forEach((k) => { try { localStorage.removeItem(k); } catch { /* gesperrt */ } });
  male('#nav', ''); $('#lage').textContent = '';
  male('#inhalt', '<div class="karte pin"><label class="feld">PIN<input id="pin" type="password" inputmode="numeric" maxlength="4" autocomplete="off"></label></div>');
  $('#pin').focus();
}
async function anmelden(feld) {
  if (feld.value.length < 4 || feld.disabled) return;
  feld.disabled = true;
  try { await hole('/api/anmelden', { pin: feld.value }); U.pin = false; await lade(); } catch (f) {
    melde(f instanceof TypeError ? 'Keine Verbindung zum Heizungs-Rechner' : f.message);
    feld.value = ''; feld.disabled = false; feld.focus();
  }
}
async function pinSetzen(neu) {
  if (await sende('/api/pin', { alt: U.pinAlt || '', neu }, neu ? 'PIN gespeichert' : 'PIN ausgeschaltet')) { U.pinAlt = U.pinNeu = ''; zeige(); }
}
const einstellen = (d) => sende('/api/einstellungen', d);
const kalender = (d) => einstellen({ kalender: d });
// ---------- Ohne Verbindung: letzter Stand, Heizplan der nächsten Wochen und Kurven
// Der Speicher kann gesperrt oder voll sein, dann geht es ohne.
const lege = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* dann eben nicht */ } };
const nimm = (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } };
async function paket(sofort) {
  if (!sofort && Date.now() - (paket.zeit || 0) < 6e5) return;
  paket.zeit = Date.now();
  try { const p = await hole('/api/paket'); lege('stand', p.stand); lege('plan', p.plan); lege('kurven', p.kurven); } catch { paket.zeit = 0; }
}
function gemerkt(start) {
  const s = nimm('stand'), p = nimm('plan');
  if (!s) return null;
  if (!start) return s;
  const i = p ? p.tage.indexOf(s.tage[0]) : -1, tage = i < 0 ? [] : p.tage.slice(i + start, i + start + 7);
  if (tage.length < 7) return null;
  return { ...s, tage, raeume: s.raeume.map((r) => ({ ...r, ...p.raeume[r.id] })), vorkommen: p.vorkommen.filter((v) => v.bis > tage[0] && v.von < tage[6] + 'T24') };
}
// Ist der gemerkte Stand schon Tage alt, trotzdem beim heutigen Tag beginnen.
function aufHeute() {
  const d = new Date(), tag = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const n = Math.round((dt(tag + 'T12:00') - dt(S.jetzt.slice(0, 10) + 'T12:00')) / 864e5), s = n > 0 && gemerkt(n - (n % 7));
  if (s) { S = s; U.start = n - (n % 7); U.tag = n % 7; U.versetzt = true; }
}
// Schaltbefehle laufen der Reihe nach. Das Angetippte zeigt sofort, was es werden soll; alles andere bleibt, wie es ist.
let reihe = Promise.resolve();
function schalte(pfad, daten, was, an = true) {
  const auftrag = { an };
  U.warte[was] = auftrag; zeige();
  reihe = reihe.then(async () => {
    const gut = U.weg === false && await sende(pfad, daten);
    if (U.warte[was] === auftrag) delete U.warte[was];
    if (gut) zeige(); else await lade();
  }).catch(() => {});
}
async function lade() {
  if (U.pin) return;
  try {
    const start = U.versetzt ? 0 : U.start, s = await hole(`/api/stand?ab=${start}`);
    if (U.versetzt) { U.versetzt = false; U.start = U.tag = 0; }
    S = s; U.weg = false;
    if (!start) lege('stand', S);
    paket(); nachsehen();
    if (U.raum) { await ladeVerlauf(); if (U.raum) detail(); }
  } catch {
    if (U.pin) return;
    if (S && !U.weg) { U.weg = true; if (!U.start && !U.tag) aufHeute(); if (U.raum) detail(); }
    U.weg = true;
  }
  // Nicht neu zeichnen, während jemand tippt.
  if (S && !['INPUT', 'SELECT'].includes(document.activeElement.tagName)) zeige(); else if (S) kopf();
  if (!S) male('#inhalt', '<p>Keine Verbindung zum Heizungs-Rechner. Bist du im richtigen WLAN?</p>');
}
async function ladeVerlauf() {
  const { raum, stunden } = U;
  let v;
  try { v = await hole(`/api/verlauf?raum=${raum}&stunden=${stunden}`); } catch (f) { v = nimm('kurven')?.[raum]?.[stunden]; if (!v) throw f; }
  if (U.raum === raum && U.stunden === stunden) U.verlauf = v;
}
async function blaettern(n) {
  const start = Math.max(0, U.start + n);
  if (U.weg) {
    const s = gemerkt(start);
    if (!s) return melde('Ohne Verbindung geht es nicht weiter');
    S = s; U.versetzt = false; U.start = start; return zeige();
  }
  const alt = U.start;
  U.start = start; await lade();
  if (U.weg) { const s = gemerkt(start); if (s) S = s; else U.start = alt; zeige(); }
}

// ---------- Kopf
function kopf() {
  const art = { demo: S.beispiel ? 'Demo mit Beispielhaus' : 'Demo', lesen: 'nur Überwachung', live: 'verbunden' }[S.betrieb];
  $('#lage').textContent = U.weg !== false ? (U.weg ? 'Keine Verbindung' : 'Verbinde …') : `${tagName(S.jetzt)}, ${datum(S.jetzt)}, ${uhr(S.jetzt)} Uhr · ${art}`;
  const n = S.vorschlaege.length;
  male('#nav', [['plan', 'Übersicht'], ['vorschlag', schmal() ? `Kalender${n ? ` (${n})` : ''}` : `Kalender-Vorschläge${n ? ` (${n})` : ''}`], ['haus', 'Haus'], ['einst', 'Einstellungen']]
    .map(([id, t]) => `<button type="button" data-akt="tab" data-id="${id}" ${U.tab === id ? 'aria-current="page"' : ''}>${t}</button>`).join(''));
}
function zeige() {
  kopf();
  if (U.tab === 'einst') $('#inhalt').gemalt = null; // Eingabefelder immer auf den gespeicherten Wert
  male('#inhalt', (U.weg ? `<div class="hinweis" role="status">Keine Verbindung. Werte von ${tagName(S.jetzt)}, ${datum(S.jetzt)}, ${uhr(S.jetzt)} Uhr</div>` : '') + { plan, haus, vorschlag, einst }[U.tab]());
}

// ---------- Übersicht
const lage = (von, bis, tag) => {
  const h = (t) => (dt(t) - dt(tag + 'T00:00')) / 36e5;
  const p = (x) => Math.max(0, Math.min(100, ((x - VON_H) / STUNDEN) * 100));
  const l = p(h(von)), r = p(h(bis));
  return r > l ? `left:${l.toFixed(2)}%;width:${(r - l).toFixed(2)}%` : null;
};
const linien = Array.from({ length: STUNDEN - 1 }, (_, i) => i + 1).map((i) => `<i class="${(VON_H + i) % 3 ? '' : 'stark'}" style="left:${((i / STUNDEN) * 100).toFixed(2)}%"></i>`).join('');
function plan() {
  const eng = schmal(), einer = eng, aussen = S.haus.messwerte.find((m) => m.id === 'aussen');
  const tage = einer ? [S.tage[U.tag]] : S.tage;
  const marken = Array.from({ length: STUNDEN }, (_, i) => VON_H + 1 + i).filter((h) => h % (einer ? 2 : innerWidth < 1700 ? 6 : 3) === 0);
  const skala = `<div class="skala">${marken.map((h) => `<span style="left:${(((h - VON_H) / STUNDEN) * 100).toFixed(2)}%">${h}</span>`).join('')}</div>`;
  const zeile = (r) => {
    const alt = !r.gemessen || dt(S.jetzt) - dt(r.gemessen) > 15 * 6e4;
    const zustand = r.stoerung ? `<small class="warn">${esc(r.stoerung)}</small>` : alt ? `<small class="warn">${r.gemessen ? `zuletzt ${uhr(r.gemessen)} Uhr gemessen` : 'noch kein Messwert'}</small>` : r.temp < (r.abgesenkt ?? 17) - 3 ? '<small class="warn">sehr kalt, bitte prüfen</small>' : r.heizt ? '<small class="an">heizt</small>' : gesperrt(r.id) ? '<small>ausgeschlossen</small>' : '<small>abgesenkt</small>';
    const zellen = tage.map((tag) => {
      const teil = (liste, k, t) => liste.map(([a, b]) => { const l = lage(a, b, tag); return l ? `<span class="${k}" style="${l}" title="${t} ${uhr(a)} bis ${uhr(b)}"></span>` : ''; }).join('');
      const knopf = (liste, k, akt) => liste.filter((v) => v.raeume.includes(r.id) && !gesperrt(r.id)).map((v) => {
        const l = lage(v.von, v.bis, tag), t = `${k === 'vorschlag' ? 'Vorschlag: ' : ''}${v.titel}, ${uhr(v.von)} bis ${uhr(v.bis)}`;
        return l ? `<button type="button" class="${k}" style="${l}" data-akt="${akt}" data-id="${esc(v.id)}" title="${esc(t)}" aria-label="${esc(t)}">${einer && k === 'termin' ? `&nbsp;${uhr(v.von)}–${uhr(v.bis)}` : ''}</button>` : '';
      }).join('');
      const nun = tag === S.jetzt.slice(0, 10) ? lage(S.jetzt, plus(S.jetzt, 1), tag) : null;
      return `<div class="zelle ${einer ? 'gross' : ''}">${linien}<button type="button" class="frei" ${gesperrt(r.id) ? 'disabled' : ''} data-akt="frei" data-raum="${r.id}" data-tag="${tag}" aria-label="Heizzeit anlegen: ${esc(r.name)}, ${tagName(tag)}"></button>${teil(r.fest, 'fest', 'Fest im Gerät:')}${teil(r.bloecke, 'heizt', 'Heizt')}${knopf(S.vorschlaege, 'vorschlag', 'zuVorschlag')}${knopf(S.vorkommen, 'termin', 'aendern')}${nun ? `<i class="jetzt" style="${nun.split(';')[0]}"></i>` : ''}</div>`;
    }).join('');
    return `<div class="zeile"><button type="button" class="raum" data-akt="raum" data-id="${r.id}" aria-label="${esc(r.name)}, ${grad(r.temp)}, Verlauf ansehen"><b>${esc(r.name)}${zustand}</b><span class="grad">${grad(r.temp)}</span></button><div class="zellen">${zellen}</div></div>`;
  };
  const zurueck = `<button type="button" data-akt="weiter" data-n="-7" aria-label="7 Tage zurück" ${U.start ? '' : 'disabled'}>‹</button>`;
  const vor = '<button type="button" data-akt="weiter" data-n="7" aria-label="7 Tage weiter">›</button>';
  const aktionen = '<button type="button" class="haupt" data-akt="neu">Heizzeit anlegen</button><button type="button" data-akt="sofort">Jetzt heizen</button>';
  return `${einer ? `<div class="oben blaettern">${aktionen}${zurueck}${vor}</div>` : `<div class="leiste"><div class="leiste blaettern"><h2>${datum(tage[0])} bis ${datum(tage.at(-1))}</h2><div class="knoepfe">${zurueck}${vor}</div></div><div class="knoepfe">${aktionen}</div></div>`}
    ${S.warnungen?.length ? `<div class="hinweis" role="alert">${S.warnungen.map(esc).join('<br>')}</div>` : ''}
    ${S.schaltet.length === S.raeume.length ? '' : `<div class="hinweis">${S.schaltet.length ? 'Geschaltet wird bisher nur: ' + S.raeume.filter((r) => S.schaltet.includes(r.id)).map((r) => esc(r.name)).join(', ') + '.' : 'Probebetrieb: Heizzeiten schalten noch nicht.'}</div>`}
    ${einer ? `<div class="tage">${S.tage.map((t, i) => `<button type="button" aria-pressed="${U.tag === i}" data-akt="tag" data-n="${i}"><b>${tagName(t).slice(0, 2)}</b><br><span>${datum(t)}</span></button>`).join('')}</div>` : ''}
    <div class="karte plan"><div class="zeile kopf">${eng ? '' : '<div></div>'}<div class="zellen">${tage.map((t) => `<div>${einer ? '' : `<div class="tag">${tagName(t)}, ${datum(t)}</div>`}${skala}</div>`).join('')}</div></div>
    ${S.raeume.filter((r) => !gesperrt(r.id)).map(zeile).join('')}
    ${aussen ? `<div class="zeile"><button type="button" class="raum" data-akt="raum" data-id="aussen" aria-label="Außentemperatur, etwa ${grad(aussen.temp)}, Verlauf ansehen"><b>Außen<small>geschätzt</small></b><span class="grad">${grad(aussen.temp)}</span></button></div>` : ''}
    <div class="legende"><span><i style="background:var(--heiz)"></i>Heizzeit</span><span><i style="background:var(--vor)"></i>Vorheizen</span><span><i style="background:#DCEBF7;border:2px dashed var(--blau)"></i>Vorschlag</span>${S.schaltet.length < S.raeume.length ? '<span><i style="background:var(--fest)"></i>Alte feste Zeit im Gerät</span>' : ''}</div></div>
    <p class="leise">Balken antippen: Heizzeit anlegen. Raum antippen: Verlauf.</p>
    <h3>Heizzeiten</h3><div class="liste">${S.vorkommen.map((v) => `<button type="button" data-akt="aendern" data-id="${esc(v.id)}"><span><b>${esc(v.titel)}</b></span><span>${wann(v)}${v.woche ? `, wöchentlich${v.woche_bis ? ` bis ${datum(v.woche_bis)}${v.woche_bis.slice(0, 4)}` : ''}` : ''}</span><span class="leise">${v.raeume.map((r) => esc(name(r))).join(', ')}</span><span class="heiztext">${heizText(v)}</span></button>`).join('') || '<p class="leise">Keine in diesen Tagen.</p>'}</div>`;
}

// ---------- Raumauswahl (Dialog, Vorschläge, Regeln, Gruppen)
function raumwahl(raeume, ziel, gruppen = true) {
  const offen = S.raeume.filter((r) => !gesperrt(r.id)), rest = (g) => g.raeume.filter((r) => !gesperrt(r));
  const gr = gruppen ? [{ id: 'alle', name: 'Alle Räume', raeume: offen.map((r) => r.id) }, ...S.gruppen.filter((g) => rest(g).length)] : [];
  return `${gr.length ? `<div class="chips">${gr.map((g) => chip(rest(g).every((r) => raeume.includes(r)), g.name, 'gruppe', `data-ziel="${ziel}" data-id="${esc(g.id)}" style="font-weight:600"`)).join('')}</div>` : ''}
    <div class="chips">${offen.map((r) => chip(raeume.includes(r.id), r.name, 'raumchip', `data-ziel="${ziel}" data-id="${r.id}"`)).join('')}</div>`;
}
function waehle(ziel, umschalten) {
  const [art, id] = [ziel.split(':')[0], ziel.slice(ziel.indexOf(':') + 1)];
  if (art === 'ed') { ED.raeume = umschalten(ED.raeume); dialog(); }
  if (art === 'vor') { const w = wahlVon(S.vorschlaege.find((v) => v.id === id)); w.raeume = umschalten(w.raeume); zeige(); }
  if (art === 'grp') sende('/api/gruppen', { gruppen: S.gruppen.map((g) => (g.id === id ? { ...g, raeume: umschalten(g.raeume) } : g)) });
  if (art === 'regel') kalender({ regeln: S.einstellungen.kalender.regeln.map((r, i) => (i === +id ? { ...r, raeume: umschalten(r.raeume) } : r)) });
}

// ---------- Kalender-Vorschläge
function kalStand() {
  const k = S.kalender;
  if (!k?.verbunden) return '';
  const heute = k.zeit?.slice(0, 10) === S.jetzt.slice(0, 10);
  const text = k.laeuft ? 'Wird abgerufen …' : k.zeit ? `Abgerufen ${heute ? 'heute' : `${tagName(k.zeit)}, ${datum(k.zeit)}`}, ${uhr(k.zeit)} Uhr` : 'Noch nicht abgerufen';
  return `${k.fehler && !k.laeuft ? `<div class="hinweis" role="alert">${esc(k.fehler)}</div>` : ''}${k.nur_belegt ? '<div class="hinweis">Der Link zeigt nur frei/gebucht. Bitte in Outlook „Kann alle Details anzeigen“ wählen.</div>' : ''}
    <div class="leiste"><span class="leise">${text}</span><button type="button" data-akt="kjetzt" ${k.laeuft ? 'disabled' : ''}>Jetzt abrufen</button></div>`;
}
// Kurz nach dem Verbinden nachsehen, ob der Abruf fertig ist.
function nachsehen() { clearTimeout(U.nachsehen); if (S.kalender?.laeuft && !U.weg) U.nachsehen = setTimeout(lade, 1500); }
const wahlVon = (v) => (U.wahl[v.id] ??= { raeume: [...v.raeume], offen: !v.klar, merken: false, trennen: false });
function vorschlag() {
  const e = S.einstellungen, alle = [...S.vorschau, ...S.vorschlaege.map((v) => ({ ...v, raeume: wahlVon(v).raeume }))];
  const klare = S.vorschlaege.filter((v) => v.klar && wahlVon(v).raeume.length);
  const karten = S.vorschlaege.map((v) => {
    const w = wahlVon(v);
    const davor = e.bruecke && alle.find((t) => t.id !== v.id && t.raeume.some((r) => w.raeume.includes(r)) && t.bis <= v.von && dt(v.von) - dt(t.bis) <= e.bruecke_min * 6e4);
    return `<article class="karte" id="v-${esc(v.id)}"><div class="leiste" style="flex-wrap:nowrap;align-items:flex-start"><div><h3>${esc(v.titel)}</h3><div>${wann(v)}</div>${v.ort ? `<div class="leise">Ort: ${esc(v.ort)}</div>` : ''}</div><span class="marke ${v.klar ? '' : 'unklar'}">${v.klar ? 'Raum erkannt' : 'Raum unklar'}</span></div>
      ${w.offen ? `<div style="font-weight:600">Welcher Raum?</div>${raumwahl(w.raeume, 'vor:' + esc(v.id))}<label class="wahl"><input type="checkbox" data-aend="merken" data-id="${esc(v.id)}" ${w.merken ? 'checked' : ''}>Für „${esc(v.titel)}“ merken</label>` : `<div><b>${w.raeume.map((r) => esc(name(r))).join(', ')}</b></div>`}
      ${davor ? `<label class="wahl kasten"><input type="checkbox" data-aend="durch" data-id="${esc(v.id)}" ${w.trennen ? '' : 'checked'}>Durchheizen (nur ${(dt(v.von) - dt(davor.bis)) / 6e4} min nach „${esc(davor.titel)}“)</label>` : ''}
      <div class="leiste"><span class="heiztext">${davor && !w.trennen ? `Heizt durch bis ${uhr(plus(v.bis, e.nach))} Uhr` : heizText({ ...v, raeume: w.raeume }, true)}</span><div class="knoepfe"><button type="button" data-akt="ablehnen" data-id="${esc(v.id)}">Nicht heizen</button>${w.offen ? '' : `<button type="button" data-akt="oeffnen" data-id="${esc(v.id)}">Raum ändern</button>`}<button type="button" class="haupt" data-akt="nehmen" data-id="${esc(v.id)}" ${w.raeume.length ? '' : 'disabled'}>Übernehmen</button></div></div></article>`;
  }).join('');
  return `<div class="schmal"><div class="leiste"><h2>Kalender-Vorschläge</h2>${klare.length > 1 ? `<button type="button" class="haupt" data-akt="alleNehmen">${klare.length} erkannte übernehmen</button>` : ''}</div>
    ${kalStand() || `<p class="leise">${S.betrieb !== 'live' ? 'Beispieltermine, noch kein Kalender verbunden.' : 'Noch kein Kalender verbunden (Einstellungen).'}</p>`}${karten || '<div class="karte">Keine offenen Vorschläge.</div>'}</div>`;
}

// ---------- Detailfenster: Temperaturverlauf eines Raums
function detail() {
  const d = $('#dialog'), raum = S.raeume.find((x) => x.id === U.raum), r = raum || S.haus.messwerte.find((x) => x.id === U.raum);
  if (!r) return;
  d.className = 'breit';
  const mehrere = [S.raeume.find((x) => x.id === S.extra_raum), ...S.haus.messwerte.filter((m) => m.id !== 'aussen')];
  d.innerHTML = `<div class="detail"><div class="leiste"><h2>${esc(r.name)}</h2><b class="gross">${grad(r.temp)}</b></div>${r.hinweis ? `<p class="leise">${esc(r.hinweis)}</p>` : ''}
    ${mehrere.includes(r) ? `<div class="chips">${mehrere.map((m) => chip(m === r, `${m.id === S.extra_raum ? 'Raumfühler' : m.name} ${grad(m.temp)}`, 'raum', `data-id="${m.id}"`)).join('')}</div>` : ''}
    <div class="chips">${[[24, '24 Stunden'], [72, '3 Tage'], [168, '7 Tage']].map(([n, t]) => chip(U.stunden === n, t, 'stunden', `data-n="${n}"`)).join('')}</div>
    ${U.weg ? `<p class="leise">Keine Verbindung. Stand ${datum(U.verlauf.bis)} ${uhr(U.verlauf.bis)} Uhr</p>` : ''}<div class="kurve">${kurve(U.verlauf)}<div class="tipp"></div></div>
    <div class="legende"><span><i style="background:var(--blau);height:3px"></i>Temperatur${S.betrieb === 'demo' ? ' (simuliert)' : ''}</span>${!raum ? '' : !S.schaltet.includes(r.id) ? '<span><i style="background:#D3DDE2"></i>Alte feste Zeit</span>' : '<span><i style="background:#FFC49E"></i>Heizzeit</span><span><i style="background:#FFE6D8"></i>Vorheizen</span>'}${raum ? '<span>Ø = Schnitt in der Heizzeit</span>' : ''}</div>
    <div class="fuss"><button type="button" data-akt="zu">Schließen</button></div></div>`;
  if (!d.open) d.showModal();
  kurveBinden();
}
const K = { b: 0, h: 0, l: 36, r: 16, o: 46, u: 28 };
function kurve(v) {
  const eng = schmal();
  K.b = Math.max(300, Math.min(innerWidth * (eng ? 1 : 0.92), 1040) - (eng ? 32 : 48)); K.h = eng ? 320 : 400;
  if (v.punkte.length < 2) return '<p class="leise">Noch keine Messwerte.</p>';
  const w = v.punkte.map((p) => p[1]), aussen = v.raum === 'aussen', lo = Math.floor(Math.min(...w, aussen ? 99 : 17) - 0.5), hi = Math.ceil(Math.max(...w, aussen ? -99 : 22) + 0.3);
  const t0 = +dt(v.von), t1 = +dt(v.bis), unten = K.h - K.u;
  K.x = (t) => K.l + ((Math.min(t1, Math.max(t0, +dt(t))) - t0) / (t1 - t0)) * (K.b - K.l - K.r);
  K.y = (g) => unten - ((g - lo) / (hi - lo)) * (unten - K.o);
  const band = (a, b, farbe) => `<rect x="${K.x(a)}" y="${K.o}" width="${Math.max(1, K.x(b) - K.x(a))}" height="${unten - K.o}" fill="${farbe}"/>`;
  const eigene = v.zeiten.filter((z) => !z.fest), feste = v.zeiten.filter((z) => z.fest);
  const baender = feste.map((z) => band(z.von, z.bis, '#D3DDE2')).concat(v.bloecke.map(([a, b]) => band(a, b, '#FFE6D8')), eigene.map((z) => band(z.von, z.bis, '#FFC49E'))).join('');
  // Beschriftung über den Bändern; was sich überschneiden würde, entfällt.
  const belegt = [], schilder = [...eigene, ...feste].map((z) => {
    if (z.schnitt == null) return '';
    const wert = `Ø ${z.schnitt.toFixed(1).replace('.', ',')}°`, titel = z.fest ? '' : z.titel.replace(' (Beispiel)', ''), voll = titel.length * 7;
    const mitte = (K.x(z.von) + K.x(z.bis)) / 2;
    const passt = (breite) => { const x = Math.max(K.l + breite / 2, Math.min(K.b - breite / 2, mitte)); return belegt.some(([a, b]) => x - breite / 2 < b + 6 && x + breite / 2 > a - 6) ? null : x; };
    let x = titel && U.stunden < 168 | !eng ? passt(Math.max(voll, 50)) : null, mitTitel = x != null;
    if (!mitTitel) x = passt(50);
    if (x == null) return '';
    const halb = (mitTitel ? Math.max(voll, 50) : 50) / 2; belegt.push([x - halb, x + halb]);
    return `<text x="${x}" text-anchor="middle">${mitTitel ? `<tspan x="${x}" y="18">${esc(titel)}</tspan>` : ''}<tspan x="${x}" y="36" font-weight="700" fill="#17242B">${wert}</tspan></text>`;
  }).join('');
  const stufe = hi - lo > 9 ? 4 : 2, yl = [];
  for (let g = Math.ceil(lo / stufe) * stufe; g <= hi; g += stufe) yl.push(`<line x1="${K.l}" x2="${K.b - K.r}" y1="${K.y(g)}" y2="${K.y(g)}" stroke="#17303B" stroke-opacity=".13"/><text x="${K.l - 8}" y="${K.y(g) + 4}" text-anchor="end">${g}°</text>`);
  const xl = [], st = U.stunden === 24 ? (eng ? 6 : 3) : 24;
  for (const d = dt(v.von.slice(0, 10) + 'T00:00'); +d <= t1; d.setHours(d.getHours() + st)) {
    if (+d < t0) continue;
    const x = K.x(d), s = iso(d);
    xl.push(`<line x1="${x}" x2="${x}" y1="${unten}" y2="${unten + 5}" stroke="#8CA0AA"/>`);
    if (x > K.l + 8 && x < K.b - 18) xl.push(`<text x="${x}" y="${K.h - 6}" text-anchor="middle">${st === 24 ? tagName(s).slice(0, 2) + (eng ? '' : ' ' + datum(s)) : d.getHours() + ' Uhr'}</text>`);
  }
  const linie = v.punkte.map((p, i) => `${i ? 'L' : 'M'}${K.x(p[0]).toFixed(1)} ${K.y(p[1]).toFixed(1)}`).join(''), ende = v.punkte.at(-1);
  return `<svg viewBox="0 0 ${K.b} ${K.h}" role="img" aria-label="Temperaturkurve, ${grad(Math.min(...w))} bis ${grad(Math.max(...w))}" font-size="13" fill="#3B4E58">${baender}${yl.join('')}${xl.join('')}<path d="${linie}" fill="none" stroke="#1B5E92" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/><circle cx="${K.x(ende[0])}" cy="${K.y(ende[1])}" r="5" fill="#1B5E92" stroke="#fff" stroke-width="2"/>${schilder}<g class="zeiger" style="display:none"><line y1="${K.o}" y2="${unten}" stroke="#17242B"/><circle r="5" fill="#1B5E92" stroke="#fff" stroke-width="2"/></g></svg>`;
}
function kurveBinden() {
  const svg = $('.kurve svg'), tipp = $('.tipp'); if (!svg) return;
  const pt = U.verlauf.punkte;
  svg.onpointermove = svg.onpointerdown = (e) => {
    const k = svg.getBoundingClientRect(), x = ((e.clientX - k.left) / k.width) * K.b;
    const p = pt.reduce((a, b) => (Math.abs(K.x(b[0]) - x) < Math.abs(K.x(a[0]) - x) ? b : a)), px = K.x(p[0]);
    const z = svg.querySelector('.zeiger'); z.style.display = ''; z.setAttribute('transform', `translate(${px} 0)`); z.querySelector('circle').setAttribute('cy', K.y(p[1]));
    tipp.textContent = `${tagName(p[0]).slice(0, 2)} ${uhr(p[0])} Uhr: ${grad(p[1])}`; tipp.style.display = 'block';
    tipp.style.left = `${Math.min(k.width - tipp.offsetWidth, Math.max(0, (px / K.b) * k.width - tipp.offsetWidth / 2))}px`;
  };
  svg.onpointerleave = () => { tipp.style.display = 'none'; svg.querySelector('.zeiger').style.display = 'none'; };
}

// ---------- Haus: Licht, Fenster, Jalousien, Technik
function haus() {
  const h = S.haus, wannKurz = (t) => (t.slice(0, 10) === S.jetzt.slice(0, 10) ? uhr(t) : `${datum(t)} ${uhr(t)}`);
  if (!h.gemessen) return '<p>Wird gelesen …</p>';
  const feld = (name, text, an, art = '') => `<div class="feldchen ${an ? 'an ' + art : ''}"><b>${esc(name)}</b><span>${text}</span></div>`;
  const zustand = (t, ja, nein) => (t.an == null ? '?' : (t.an ? ja : nein) + (t.an && t.seit ? ` seit ${wannKurz(t.seit)}` : ''));
  const zu = U.weg !== false || S.betrieb === 'lesen'; // gerade nicht schaltbar
  const wartet = (was) => (U.warte[was] ? 'class="wartet" aria-busy="true"' : '');
  const licht = h.licht.map((g) => ({ ...g, teile: g.teile.map((t) => { const w = U.warte[`licht|${g.gruppe}|${t.name}`]; return w && w.an !== t.an ? { ...t, an: w.an, seit: null } : t; }) }));
  const an = licht.flatMap((g) => g.teile).filter((t) => t.an).length;
  const tasten = (name, worte) => `<div class="tasten">${[worte[0], 'stopp', worte[1]].map((w) => `<button type="button" ${wartet(`fahr|${name}|${w}`)} data-akt="fahr" ${name ? `data-name="${esc(name)}"` : ''} data-richtung="${w}" aria-label="${esc(name || 'Alle Jalousien')}: ${w}" ${zu ? 'disabled' : ''}>${{ hoch: '▲', runter: '▼', stopp: '■', auf: 'Auf', zu: 'Zu' }[w]}</button>`).join('')}</div>`;
  const zeilen = [
    ['Wind', h.wind == null ? '–' : `${h.wind} % der Sturmgrenze`],
    ['Sturmschutz', h.sturm == null ? '–' : h.sturm ? 'aktiv, Jalousien gesperrt' : 'aus'],
    ['Heizventile offen', h.ventile.length ? h.ventile.map(esc).join(', ') : 'keine'],
    ['Warmwasser-Pumpe', h.pumpe == null ? '?' : h.pumpe ? 'läuft' : 'aus'],
    ['Abzug Küche, Lüfter', h.abzug == null ? '?' : h.abzug ? 'läuft' : 'aus'],
    ...(h.unbekannt.length ? [['An, Bedeutung unbekannt', h.unbekannt.map(esc).join('; ')]] : []),
  ];
  return `<div class="zwei"><div class="stapel">
    <div class="karte"><div class="leiste"><h3>Licht</h3><span class="leise">${an ? an + ' an' : 'alles aus'}</span></div>
      ${licht.map((g) => {
        const knopf = (an) => `<button type="button" ${wartet(`alle|${g.gruppe}|${an}`)} data-akt="alleLichter" data-gruppe="${esc(g.gruppe)}" data-an="${an}" aria-label="${esc(g.gruppe)}: alle ${an ? 'an' : 'aus'}" ${zu ? 'disabled' : ''}>Alle ${an ? 'an' : 'aus'}</button>`;
        return `<div><div class="leiste"><b>${esc(g.gruppe)}</b>${g.teile.length > 1 && !g.teile[0].nur ? `<div class="knoepfe klein">${knopf(1)}${knopf(0)}</div>` : ''}</div><div class="felder">${g.teile.map((t) => `<button type="button" class="feldchen ${t.an ? 'an hell' : ''}" aria-pressed="${!!t.an}" data-akt="licht" data-gruppe="${esc(g.gruppe)}" data-name="${esc(t.name)}" data-an="${t.an ? 0 : 1}" ${zu || t.nur || t.an == null ? 'disabled' : ''}><b>${esc(t.name)}</b><span>${zustand(t, 'an', 'aus')}${t.nur ? ' · nur Anzeige' : ''}</span></button>`).join('')}</div></div>`;
      }).join('')}</div>
    </div><div class="stapel">
    <div class="karte"><div class="leiste"><h3>Fenster</h3><div class="knoepfe klein"><button type="button" ${wartet('fenster')} data-akt="fensterZu" aria-label="Alle Fenster zu" ${zu ? 'disabled' : ''}>Alle zu</button></div></div>
      <div class="felder">${h.fenster.map((t) => feld(t.name, zustand(t, 'auf', 'zu'), t.an)).join('')}</div><p class="leise">Nach dem letzten Befehl, nicht gemessen. Öffnen geht nur am Taster.</p></div>
    <div class="karte"><h3>Jalousien, Leinwand, Vorhang</h3>
      <div class="antrieb"><b>Alle Jalousien</b>${tasten('', ['hoch', 'runter'])}</div>
      ${h.antriebe.map((a) => `<div class="antrieb ${a.faehrt ? 'an' : ''}"><span><b>${esc(a.name)}</b><br><span class="leise">${a.faehrt ? `fährt ${a.faehrt}` : a.zuletzt ? `zuletzt ${a.zuletzt}, ${wannKurz(a.zeit)}` : 'steht'}</span></span>${tasten(a.name, a.worte || ['hoch', 'runter'])}</div>`).join('')}</div>
    <div class="karte"><h3>Technik</h3>${zeilen.map(([n, t]) => `<div class="paar"><span>${n}</span><b>${t}</b></div>`).join('')}</div>
    </div></div>`;
}

// ---------- Einstellungen
const stufe = (wert, einheit, akt, daten, was) => `<div class="stufe"><button type="button" data-akt="${akt}" data-d="-1" ${daten} aria-label="${esc(was)} verringern">−</button><b>${wert} ${einheit}</b><button type="button" data-akt="${akt}" data-d="1" ${daten} aria-label="${esc(was)} erhöhen">+</button></div>`;
const uhrText = (m) => { m = Math.abs(m); const t = Math.floor(m / 1440), h = Math.floor(m / 60) % 24; return m < 120 ? m + ' min' : (t ? t + (t > 1 ? ' Tage ' : ' Tag ') : '') + h + ':' + String(m % 60).padStart(2, '0') + ' h'; };
function einst() {
  const e = S.einstellungen, k = e.kalender;
  const regler = (n, hilfe, feld) => `<div class="regler"><div><b>${n}</b><div class="leise">${hilfe}</div></div>${stufe(e[feld], 'min', 'zahl', `data-feld="${feld}"`, n)}</div>`;
  const geraete = [...new Set(S.raeume.map((r) => r.geraet))].sort();
  const weg = { outlook: 'Outlook im Browser: Einstellungen → Kalender → Freigegebene Kalender → „Kalender veröffentlichen“, „Kann alle Details anzeigen“, ICS-Link kopieren.', google: 'Google Kalender im Browser: Einstellungen des Kalenders → „Privatadresse im iCal-Format“ kopieren.', ics: 'Der Link endet meist auf .ics.' };
  return `<h2>Einstellungen</h2><div class="zwei"><div class="stapel">
    <div class="karte"><h3>Wann wird geheizt?</h3>${regler('Vorheizen', 'vor Beginn', 'vor')}${regler('Ausschalten', e.nach < 0 ? 'vor dem Ende' : 'nach dem Ende', 'nach')}
      <div class="regler"><div><label class="wahl" style="font-weight:600"><input type="checkbox" data-aend="bruecke" ${e.bruecke ? 'checked' : ''}>Pausen überbrücken</label><div class="leise">Bei kurzen Pausen durchheizen</div></div>${e.bruecke ? stufe(e.bruecke_min, 'min', 'zahl', 'data-feld="bruecke_min"', 'Pause') : ''}</div></div>
    <div class="karte"><h3>Räume</h3><p class="leise">Haken: wird geheizt. Minuten: Vorheizen.</p>${S.raeume.map((r) => `<div class="regler"><label class="wahl"><input type="checkbox" data-aend="raumAn" data-id="${r.id}" ${gesperrt(r.id) ? '' : 'checked'}><span>${esc(r.name)}${e.raum_vor[r.id] == null || gesperrt(r.id) ? '' : ' <b>(eigener Wert)</b>'}</span></label>${gesperrt(r.id) ? '<span class="leise">wird nicht geheizt</span>' : stufe(vorlauf(r.id), 'min', 'raumvor', `data-id="${r.id}"`, r.name)}</div>`).join('')}</div>
    <div class="karte"><h3>Absenktemperatur</h3><p class="leise">Gilt, wenn nicht geheizt wird (12 bis 20 °C).</p>${S.raeume.map((r) => { const g = U.absenk[r.id] ?? r.abgesenkt; return `<div class="regler"><span>${esc(r.name)}</span>${g == null ? '<span class="leise">wird gelesen …</span>' : stufe(g.toFixed(1).replace('.', ','), '°C', 'absenk', `data-id="${r.id}"`, 'Absenktemperatur ' + r.name)}</div>`; }).join('')}</div>
    <div class="karte"><h3>Raumgruppen</h3><p class="leise">Gelten für alle Nutzer.</p>${S.gruppen.map((g) => `<div class="regel"><label class="feld">Name<input type="text" value="${esc(g.name)}" data-aend="gname" data-id="${esc(g.id)}" maxlength="60"></label><button type="button" data-akt="gweg" data-id="${esc(g.id)}" aria-label="Gruppe ${esc(g.name)} löschen">Löschen</button>${raumwahl(g.raeume, 'grp:' + esc(g.id), false)}</div>`).join('')}<button type="button" data-akt="gneu">Gruppe hinzufügen</button></div>
    </div><div class="stapel">
    <div class="karte"><h3>Kalender</h3>${S.kalender?.verbunden ? `<div class="paar"><span><b>Verbunden</b><br><span class="leise">${esc(S.kalender.verbunden)}</span></span><button type="button" data-akt="ktrennen" ${U.trennen ? 'class="gefahr"' : ''}>${U.trennen ? 'Wirklich trennen?' : 'Trennen'}</button></div>${kalStand()}` : `
      <label class="feld">Art des Kalenders<select data-aend="kart">${[['outlook', 'Outlook / Microsoft 365'], ['google', 'Google Kalender'], ['ics', 'Anderer Kalender']].map(([w, t]) => `<option value="${w}" ${k.art === w ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
      <p class="leise">${weg[k.art] ?? weg.ics}</p>
      <label class="feld">Link<input type="url" value="${esc(U.klink || '')}" data-aend="klink" placeholder="https://…" autocomplete="off"></label>
      <button type="button" class="haupt" data-akt="kverbinden">Verbinden</button>`}
      <div class="regler"><div><b>Abrufen alle</b></div>${stufe(k.abgleich, 'min', 'kzahl', 'data-feld="abgleich" data-s="15"', 'Abgleich')}</div>
      <div class="regler"><div><b>Vorausschau</b></div>${stufe(k.vorschau, k.vorschau === 1 ? 'Tag' : 'Tage', 'kzahl', 'data-feld="vorschau" data-s="1"', 'Vorausschau')}</div>
      <div><b>Wenn der Raum klar ist</b><label class="wahl"><input type="radio" name="auto" data-aend="auto" value="0" ${k.auto ? '' : 'checked'}>nur vorschlagen</label><label class="wahl"><input type="radio" name="auto" data-aend="auto" value="1" ${k.auto ? 'checked' : ''}>automatisch übernehmen</label></div></div>
    <div class="karte"><h3>Räume im Kalender erkennen</h3><p class="leise">Nur nötig, wenn kein Raumname im Termin steht.</p>
      ${k.regeln.map((r, i) => `<div class="regel"><label class="feld">Steht im Termin<input type="text" value="${esc(r.text)}" data-aend="rtext" data-id="${i}" placeholder="z. B. Spielgruppe" maxlength="60"></label><button type="button" data-akt="rweg" data-id="${i}" aria-label="Regel löschen">Löschen</button>${raumwahl(r.raeume, 'regel:' + i)}</div>`).join('')}
      <button type="button" data-akt="rneu">Regel hinzufügen</button></div>
    <div class="karte"><h3>Uhren in den Steuergeräten</h3><p class="leise">Werden automatisch abgelesen und eingerechnet.</p>${geraete.map((g) => { const m = e.uhren[g] || 0; return `<div class="paar"><span><b>Gerät ${g}</b><br><span class="leise">${S.raeume.filter((r) => r.geraet === g).map((r) => esc(r.name)).join(', ')}</span></span><span>${m ? `${uhrText(m).replace(/^[-−+]\s?/, '')} ${m > 0 ? 'nach' : 'vor'}` : 'genau'}</span></div>`; }).join('')}</div>
    <div class="karte"><h3>PIN</h3><p class="leise">Wird je Gerät einmal abgefragt.${S.pin ? ' Beim Ändern müssen sich alle anderen neu anmelden.' : ''}</p>
      ${S.pin ? `<label class="feld">Bisherige PIN<input type="text" inputmode="numeric" maxlength="4" autocomplete="off" value="${esc(U.pinAlt || '')}" data-aend="pinAlt"></label>` : ''}
      <label class="feld">Neue PIN, 4 Ziffern<input type="text" inputmode="numeric" maxlength="4" autocomplete="off" value="${esc(U.pinNeu || '')}" data-aend="pinNeu"></label>
      <div class="knoepfe"><button type="button" class="haupt" data-akt="pinSetzen">${S.pin ? 'Ändern' : 'Einschalten'}</button>${S.pin ? '<button type="button" data-akt="pinWeg">Ausschalten</button>' : ''}</div></div>
    <div class="karte"><h3>Sicherung</h3><p class="leise">${/; wv\)/.test(navigator.userAgent) ? 'Geht nur im Browser, am besten am Computer.' : 'Alle Heizzeiten, Einstellungen und Temperaturen, auch für den Umzug auf einen neuen Rechner. Enthält den Kalender-Link.'}</p>
      ${/; wv\)/.test(navigator.userAgent) ? '' : U.datei ? `<div class="hinweis">„${esc(U.datei.name)}“ ersetzt die jetzigen Heizzeiten und Einstellungen.</div><div class="knoepfe"><button type="button" class="haupt" data-akt="einspielen">Einspielen</button><button type="button" data-akt="dateiWeg">Abbrechen</button></div>` : '<div class="knoepfe"><button type="button" data-akt="sichern">Herunterladen</button><button type="button" data-akt="dateiWahl">Einspielen …</button></div>'}</div>
    <div class="karte app"><h3>App fürs Handy</h3><p>Nur im richtigen WLAN.</p>${S.apk ? '<a href="/easy-heizung.apk" download>Android-App herunterladen</a><img class="qr" src="/qr.svg" alt="QR-Code zum Herunterladen" width="180" height="180">' : '<div class="bald">Android-App folgt</div>'}</div>
    </div></div>`;
}

// ---------- Dialog Heizzeit
function dialog() {
  const d = $('#dialog'), tag = ED.von.slice(0, 10), endeFalsch = ED.woche && ED.woche_bis && ED.woche_bis < tag;
  const gut = ED.raeume.length && ED.bis > ED.von && !endeFalsch;
  d.innerHTML = `<form method="dialog"><h2>${ED.id ? 'Heizzeit ändern' : ED.sofort ? 'Jetzt heizen' : 'Heizzeit anlegen'}</h2>
    <label class="feld">Wofür?<input type="text" value="${esc(ED.titel)}" data-aend="titel" placeholder="z. B. Chorprobe" maxlength="80"></label>
    <div style="font-weight:600">Räume</div>${raumwahl(ED.raeume, 'ed:')}
    <label class="feld">Tag<input type="date" value="${tag}" data-aend="datum"></label>
    <div class="zwei" style="grid-template-columns:repeat(2,minmax(0,1fr))"><label class="feld">Beginn<input type="time" value="${uhr(ED.von)}" data-aend="von"></label><label class="feld">Ende<input type="time" value="${uhr(ED.bis)}" data-aend="bis"></label></div>
    <label class="wahl"><input type="checkbox" data-aend="woche" ${ED.woche ? 'checked' : ''}>Jede Woche wiederholen</label>
    ${ED.woche ? `<label class="feld">Wiederholen bis (leer = ohne Ende)<input type="date" value="${ED.woche_bis || ''}" min="${tag}" data-aend="wocheBis"></label>` : ''}
    <div class="hinweis">${endeFalsch ? 'Die Wiederholung muss nach dem ersten Tag enden.' : ED.bis <= ED.von ? 'Das Ende muss nach dem Beginn liegen.' : ED.sofort && ED.raeume.length ? `Heizt sofort bis ${uhr(plus(ED.bis, S.einstellungen.nach))} Uhr` : heizText(ED, !ED.id)}</div>
    <div class="fuss">${ED.id ? '<button type="button" class="gefahr" data-akt="loeschen">Löschen</button>' : ''}<button type="button" data-akt="zu">Abbrechen</button><button type="button" class="haupt" data-akt="speichern" ${gut ? '' : 'disabled'}>Speichern</button></div></form>`;
  d.className = '';
  if (!d.open) d.showModal();
}
const oeffne = (n) => { ED = { titel: '', raeume: [], woche: false, ...n }; dialog(); };

// ---------- Bedienung
const AKT = {
  licht: (d) => schalte('/api/licht', { gruppe: d.gruppe, name: d.name, an: d.an === '1' }, `licht|${d.gruppe}|${d.name}`, d.an === '1'),
  alleLichter: (d) => schalte('/api/licht', { gruppe: d.gruppe, an: d.an === '1' }, `alle|${d.gruppe}|${d.an}`),
  fahr: (d) => schalte('/api/fahren', d.name ? { name: d.name, richtung: d.richtung } : { richtung: d.richtung }, `fahr|${d.name || ''}|${d.richtung}`),
  fensterZu: () => schalte('/api/fenster/zu', {}, 'fenster'),
  tab: (d) => { U.tab = d.id; zeige(); scrollTo(0, 0); },
  weiter: (d) => blaettern(+d.n), tag: (d) => { U.tag = +d.n; zeige(); },
  raum: async (d) => { U.raum = d.id; try { await ladeVerlauf(); } catch (f) { U.raum = null; throw f; } detail(); },
  stunden: async (d) => { U.stunden = +d.n; await ladeVerlauf(); detail(); },
  frei: (d, e, el) => {
    const k = el.getBoundingClientRect(), x = e.detail ? (e.clientX - k.left) / k.width : 0.7;
    const h = Math.max(6, Math.min(21.5, Math.round((VON_H + x * STUNDEN) * 2) / 2)), von = plus(d.tag + 'T00:00', h * 60);
    oeffne({ raeume: [d.raum], von, bis: plus(von, 120) });
  },
  neu: () => { const von = S.tage[schmal() ? U.tag : U.start ? 0 : 1] + 'T18:00'; oeffne({ von, bis: plus(von, 120) }); },
  sofort: () => oeffne({ titel: 'Jetzt heizen', von: S.jetzt, bis: plus(S.jetzt, 120), sofort: true }),
  aendern: (d) => oeffne({ ...S.heizzeiten.find((h) => h.id === d.id) }),
  zuVorschlag: (d) => { AKT.tab({ id: 'vorschlag' }); document.getElementById('v-' + d.id)?.scrollIntoView({ block: 'center' }); },
  raumchip: (d) => waehle(d.ziel, (r) => (r.includes(d.id) ? r.filter((x) => x !== d.id) : [...r, d.id])),
  gruppe: (d) => { const g = (d.id === 'alle' ? S.raeume.map((r) => r.id) : S.gruppen.find((x) => x.id === d.id).raeume).filter((r) => !gesperrt(r)); waehle(d.ziel, (r) => (g.every((x) => r.includes(x)) ? r.filter((x) => !g.includes(x)) : [...new Set([...r, ...g])])); },
  zu: () => { U.raum = null; $('#dialog').close(); },
  speichern: async () => {
    const tag = ED.von.slice(0, 10), ab = Math.round((dt(tag + 'T12:00') - dt(S.jetzt.slice(0, 10) + 'T12:00')) / 864e5), alt = [U.start, U.tag];
    if (!S.tage.includes(tag) && ab >= 0) { U.start = ab; U.tag = 0; } else if (S.tage.includes(tag)) U.tag = S.tage.indexOf(tag);
    if (await sende('/api/heizzeit', ED, 'Gespeichert')) $('#dialog').close(); else [U.start, U.tag] = alt;
  },
  loeschen: async () => { if (await sende('/api/heizzeit/loeschen', { id: ED.id }, 'Gelöscht')) $('#dialog').close(); },
  nehmen: (d) => { const w = U.wahl[d.id]; return sende('/api/vorschlag/uebernehmen', { id: d.id, ...w }, 'Heizzeit angelegt'); },
  ablehnen: (d) => sende('/api/vorschlag/ablehnen', { id: d.id }), oeffnen: (d) => { U.wahl[d.id].offen = true; zeige(); },
  alleNehmen: async () => { for (const v of S.vorschlaege.filter((x) => x.klar && U.wahl[x.id].raeume.length)) if (!(await sende('/api/vorschlag/uebernehmen', { id: v.id, ...U.wahl[v.id] }))) return; melde('Heizzeiten angelegt'); },
  zahl: (d) => einstellen({ [d.feld]: S.einstellungen[d.feld] + 15 * d.d }),
  // Erst senden, wenn kurz nicht mehr getippt wurde: Jeder Wert wird ins Steuergerät geschrieben.
  absenk: (d) => {
    const neu = Math.max(12, Math.min(20, (Math.round((U.absenk[d.id] ?? S.raeume.find((r) => r.id === d.id).abgesenkt) * 2) + +d.d) / 2));
    U.absenk[d.id] = neu; zeige();
    clearTimeout(U.warten?.[d.id]);
    (U.warten ??= {})[d.id] = setTimeout(async () => {
      await sende('/api/absenkung', { raum: d.id, grad: neu }, 'Gespeichert');
      if (U.absenk[d.id] === neu) delete U.absenk[d.id];
      zeige();
    }, 900);
  },
  raumvor: (d) => { const n = { ...S.einstellungen.raum_vor, [d.id]: vorlauf(d.id) + 15 * d.d }; if (n[d.id] === S.einstellungen.vor) delete n[d.id]; return einstellen({ raum_vor: n }); },
  kzahl: (d) => kalender({ [d.feld]: S.einstellungen.kalender[d.feld] + d.s * d.d }),
  kverbinden: async () => { if (!U.klink?.trim()) return melde('Bitte den Link einfügen'); if (await kalender({ adresse: U.klink })) { U.klink = ''; zeige(); } },
  ktrennen: () => { if (U.trennen) { U.trennen = false; return kalender({ adresse: '' }); } U.trennen = true; zeige(); setTimeout(() => { U.trennen = false; zeige(); }, 5000); },
  pinSetzen: () => (/^[0-9]{4}$/.test(U.pinNeu || '') ? pinSetzen(U.pinNeu) : melde('Bitte 4 Ziffern eingeben')), pinWeg: () => pinSetzen(''),
  sichern: async () => {
    const a = await fetch('/api/sicherung');
    if (a.status === 401) return pinFrage();
    if (!a.ok) return melde('Das hat nicht geklappt');
    const l = document.createElement('a'); l.href = URL.createObjectURL(await a.blob()); l.download = `easy-Heizung_${S.jetzt.slice(0, 10)}.db`; l.click();
    setTimeout(() => URL.revokeObjectURL(l.href), 60000);
  },
  dateiWahl: () => { const f = document.createElement('input'); f.type = 'file'; f.accept = '.db'; f.onchange = () => { U.datei = f.files[0]; zeige(); }; f.click(); },
  dateiWeg: () => { U.datei = null; zeige(); },
  einspielen: async () => {
    const a = await fetch('/api/sicherung', { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: U.datei }), j = await a.json();
    if (a.status === 401) return pinFrage();
    U.datei = null;
    if (a.ok) { S = j; U.start = U.tag = 0; U.wahl = {}; lege('stand', S); paket(true); }
    zeige(); melde(a.ok ? 'Eingespielt' : j.fehler);
  },
  kjetzt: () => sende('/api/kalender/abrufen', {}),
  gneu: () => sende('/api/gruppen', { gruppen: [...S.gruppen, { id: 'g' + Date.now(), name: 'Neue Gruppe', raeume: [] }] }),
  gweg: (d) => sende('/api/gruppen', { gruppen: S.gruppen.filter((g) => g.id !== d.id) }),
  rneu: () => kalender({ regeln: [...S.einstellungen.kalender.regeln, { text: '', raeume: [] }] }),
  rweg: (d) => kalender({ regeln: S.einstellungen.kalender.regeln.filter((_, i) => i !== +d.id) }),
};
const AEND = {
  titel: (el) => { ED.titel = el.value; },
  datum: (el) => { if (el.value) { const u = uhr(ED.bis); ED.von = `${el.value}T${uhr(ED.von)}`; ED.bis = `${el.value}T${u}`; ED.sofort = false; dialog(); } },
  von: (el) => { if (el.value) { ED.von = ED.von.slice(0, 11) + el.value; ED.sofort = false; dialog(); } }, bis: (el) => { if (el.value) { ED.bis = ED.von.slice(0, 11) + el.value; dialog(); } },
  woche: (el) => { ED.woche = el.checked; dialog(); }, wocheBis: (el) => { ED.woche_bis = el.value; dialog(); },
  merken: (el) => { U.wahl[el.dataset.id].merken = el.checked; }, durch: (el) => { U.wahl[el.dataset.id].trennen = !el.checked; zeige(); },
  raumAn: (el) => einstellen({ gesperrt: S.raeume.map((r) => r.id).filter((r) => (r === el.dataset.id ? !el.checked : gesperrt(r))) }),
  bruecke: (el) => einstellen({ bruecke: el.checked }), auto: (el) => kalender({ auto: el.value === '1' }),
  gname: (el) => sende('/api/gruppen', { gruppen: S.gruppen.map((g) => (g.id === el.dataset.id ? { ...g, name: el.value } : g)) }),
  kart: (el) => kalender({ art: el.value }), klink: (el) => { U.klink = el.value; }, pinAlt: (el) => { U.pinAlt = el.value; }, pinNeu: (el) => { U.pinNeu = el.value; },
  rtext: (el) => kalender({ regeln: S.einstellungen.kalender.regeln.map((r, i) => (i === +el.dataset.id ? { ...r, text: el.value } : r)) }),
};
document.addEventListener('click', async (e) => { const el = e.target.closest('[data-akt]'); if (el) { try { await AKT[el.dataset.akt](el.dataset, e, el); } catch { melde('Keine Verbindung zum Heizungs-Rechner'); } } });
document.addEventListener('change', (e) => { const f = AEND[e.target.dataset.aend]; if (f) f(e.target); });
document.addEventListener('input', (e) => { if (e.target.id === 'pin') anmelden(e.target); });
$('#dialog').addEventListener('close', () => { U.raum = null; });
document.addEventListener('submit', (e) => { e.preventDefault(); $('#dialog [data-akt=speichern]').click(); });
// ---------- Wischen: seitlich zum nächsten Reiter, Temperaturfenster nach unten zu
const REITER = ['plan', 'vorschlag', 'haus', 'einst'];
document.addEventListener('touchstart', (e) => {
  const d = $('#dialog'), ziel = e.target, t0 = e.touches[0], zeit = e.timeStamp;
  // Am Bildschirmrand gehört das Wischen dem Handy (Zurück).
  if (e.touches.length > 1 || !S || (d.open ? !U.raum || !schmal() || d.scrollTop > 0 : !ziel.closest('#inhalt') || t0.clientX < 24 || t0.clientX > innerWidth - 24 || ziel.closest('input,select'))) return;
  let art = null, x = 0, y = 0;
  const los = (m) => {
    if (m.touches.length > 1) return ende();
    x = m.touches[0].clientX - t0.clientX; y = m.touches[0].clientY - t0.clientY;
    if (!art) {
      if (Math.hypot(x, y) < 8) return;
      art = d.open ? (y > Math.abs(x) ? 'zu' : 'nichts') : Math.abs(x) > 1.5 * Math.abs(y) ? 'seite' : 'nichts';
    }
    if (art === 'nichts') return ende();
    if (m.cancelable) m.preventDefault();
    if (art === 'zu') d.style.transform = `translateY(${Math.max(0, y)}px)`;
  };
  const ende = (m) => {
    ziel.removeEventListener('touchmove', los); ziel.removeEventListener('touchend', ende); ziel.removeEventListener('touchcancel', ende);
    d.style.transform = '';
    if (m?.type !== 'touchend') return;
    const schnell = m.timeStamp - zeit < 300;
    if (art === 'zu' && y > (schnell ? 40 : 110)) AKT.zu();
    const neu = REITER[REITER.indexOf(U.tab) - Math.sign(x)];
    if (art === 'seite' && Math.abs(x) > (schnell ? 40 : 90) && neu) {
      AKT.tab({ id: neu });
      if (!matchMedia('(prefers-reduced-motion: reduce)').matches) $('#inhalt').animate([{ transform: `translateX(${-Math.sign(x) * 40}px)`, opacity: 0.3 }, { transform: 'none', opacity: 1 }], 160);
    }
  };
  // Am berührten Element, damit das Wischen auch ein Neuzeichnen übersteht.
  ziel.addEventListener('touchmove', los, { passive: false }); ziel.addEventListener('touchend', ende); ziel.addEventListener('touchcancel', ende);
}, { passive: true });
let breite = schmal(); addEventListener('resize', () => { if (S && breite !== schmal()) { breite = schmal(); zeige(); } });
S = gemerkt(0); if (S) { U.weg = null; try { zeige(); } catch { S = null; } }
lade(); setInterval(lade, 30000);
setInterval(() => { if (U.tab === 'haus' && !document.hidden && !$('#dialog').open) lade(); }, 10000);
