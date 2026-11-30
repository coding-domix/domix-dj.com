#!/usr/bin/env python3
"""Gleicht die "Next Shows" auf shows.html mit dem Google-Kalender "Bookings (DOMIX)" ab.

Eingabe: JSON-Datei mit den Kalenderterminen (Liste von Objekten mit
summary, start, end, location, organizer_self). Die Datei enthält nur, was
der Kalender liefert; gefiltert wird hier.

Regeln:
- Nur eigene Termine (organizer_self) mit Titel "DOMIX ..." gelten als Gig.
- Interne Termine (Statuscheck, Follow-up, Zahlung ...) werden ignoriert.
- Auf die Website kommen nur Titel und Ort (Stadt), nie Beschreibung,
  Gage oder Kontakte.
- Händisch gepflegte Karten bleiben unverändert. Automatisch angelegte
  Karten (data-source="kalender") werden ergänzt oder entfernt.
- "vorläufig" im Titel → nur Monat anzeigen (XX.MM.JJJJ).
- Cleanup: Karten mit vergangenem Datum (auch händische) fliegen aus
  "Next Shows" raus. Die Rubrik "Past Shows" bleibt unberührt.

Aufruf:
  python3 scripts/shows/sync_shows.py events.json [--dry-run]
Ausgabe: kurzer Bericht auf stdout. Exitcode 0 = ok (auch ohne Änderung).
"""
from __future__ import annotations

import html
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
SHOWS = ROOT / "shows.html"

LIST_OPEN = '<div class="shows-list" aria-label="Upcoming shows">'
CARD_INDENT = " " * 20
INTERN = re.compile(
    r"statuscheck|antwortcheck|orga-check|follow-up|erstanfrage|anfrage|"
    r"entwicklungscheck|zahlung|mahnung|rechnung|konditionen|technik|crew|ablauf|"
    r"klären|prüfen|cancel",
    re.IGNORECASE,
)
ENERGY = re.compile(r"energy\s+extravadance", re.IGNORECASE)


@dataclass
class Gig:
    key: str            # datetime-Attribut: JJJJ-MM-TT oder JJJJ-MM
    shown_date: str     # TT.MM.JJJJ oder XX.MM.JJJJ
    title: str
    place: str
    radio: bool
    set_time: str


def parse_start(value: str) -> datetime:
    if len(value) == 10:
        return datetime.fromisoformat(value + "T00:00:00")
    return datetime.fromisoformat(value)


def city_from_location(location: str) -> str:
    if not location:
        return ""
    parts = [p.strip() for p in location.split(",") if p.strip()]
    for part in parts:
        m = re.match(r"^\d{4}\s+(.+)$", part)
        if m:
            return m.group(1)
    return parts[0] if parts else ""


def clean_summary(summary: str) -> tuple[str, str]:
    s = re.sub(r"^\s*DOMIX\s*[–\-|:]*\s*", "", summary, flags=re.IGNORECASE)
    s = re.sub(r"\((?:[^)]*)\)", "", s)               # (FIX), (Booking FIX, Datum vorläufig)
    s = re.sub(r"\b(19|20)\d{2}\b", "", s)            # Jahreszahlen
    s = re.sub(r"\s+–\s+Malle Edition", " (Malle Edition)", s)
    parts = [p.strip(" –-") for p in re.split(r"\s[|–]\s", s) if p.strip(" –-")]
    title = parts[0] if parts else s.strip()
    venue = parts[1] if len(parts) > 1 else ""
    return re.sub(r"\s{2,}", " ", title).strip(), venue.strip()


def gigs_from_events(events: list[dict]) -> list[Gig]:
    gigs: dict[str, Gig] = {}
    for ev in events:
        summary = (ev.get("summary") or "").strip()
        if not ev.get("organizer_self") or not summary.upper().startswith("DOMIX"):
            continue
        if INTERN.search(summary) and not ENERGY.search(summary):
            continue
        start = parse_start(ev["start"])
        provisional = "vorläufig" in summary.lower()
        if provisional:
            key = start.strftime("%Y-%m")
            shown = start.strftime("XX.%m.%Y")
        else:
            key = start.strftime("%Y-%m-%d")
            shown = start.strftime("%d.%m.%Y")
        if ENERGY.search(summary):
            end = parse_start(ev["end"]) if ev.get("end") else None
            set_time = f"{start:%H:%M} - {end:%H:%M}" if end and len(ev["start"]) > 10 else ""
            gigs[key] = Gig(key, shown, "Energy Extravadance", "", True, set_time)
            continue
        title, venue = clean_summary(summary)
        place = venue or city_from_location(ev.get("location", ""))
        gigs[key] = Gig(key, shown, title, place, False, "")
    return sorted(gigs.values(), key=lambda g: g.key)


def render_card(g: Gig) -> str:
    e = html.escape
    i = CARD_INDENT
    lines = [f'{i}<article class="show-card" data-source="kalender">',
             f'{i}    <time datetime="{g.key}">{g.shown_date}</time>']
    if g.radio:
        lines += [f'{i}    <h3 class="show-card-title--nowrap">Energy Extravadance</h3>',
                  f'{i}    <p><span class="show-card-set-time">{e(g.set_time)}</span> '
                  f'<span class="show-card-date">&bull; {g.shown_date}</span></p>',
                  f'{i}    <a class="show-card-action" href="https://energy.at/radioplayer/" '
                  f'target="_blank" rel="noopener noreferrer">listen</a>']
    else:
        lines += [f'{i}    <h3>{e(g.title)}</h3>',
                  f'{i}    <p>{e(g.place)} <span class="show-card-date">&bull; {g.shown_date}</span></p>',
                  f'{i}    <button class="show-card-action" type="button" disabled>Soon</button>']
    lines.append(f"{i}</article>")
    return "\n".join(lines)


def split_list(doc: str) -> tuple[int, int, list[str]]:
    start = doc.index(LIST_OPEN) + len(LIST_OPEN)
    end = doc.index("\n" + " " * 16 + "</div>", start)
    cards = re.findall(r"[ \t]*<article class=\"show-card\"[^>]*>.*?</article>", doc[start:end], re.S)
    return start, end, cards


def card_key(card: str) -> str:
    m = re.search(r'<time datetime="([^"]+)"', card)
    return m.group(1) if m else ""


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    dry = "--dry-run" in argv
    events = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    gigs = gigs_from_events(events)
    wanted = {g.key: g for g in gigs}

    doc = SHOWS.read_text(encoding="utf-8")
    start, end, cards = split_list(doc)
    today = datetime.now(ZoneInfo("Europe/Vienna")).date().isoformat()

    kept, added, removed, unmatched_manual, past = [], [], [], [], []
    for card in cards:
        key = card_key(card)
        auto = 'data-source="kalender"' in card
        if key and key < today[: len(key)]:
            past.append(key)          # vergangene Shows aus "Next Shows" entfernen (Cleanup)
            continue
        if auto and key not in wanted:
            removed.append(key)
            continue
        if not auto and key not in wanted and key >= today[: len(key)]:
            unmatched_manual.append(key)
        kept.append(card)
    present = {card_key(c) for c in kept}
    for g in gigs:
        if g.key not in present and g.key >= today[: len(g.key)]:
            kept.append(render_card(g))
            added.append(f"{g.shown_date} {g.title}{' / ' + g.place if g.place else ''}")

    kept.sort(key=card_key)
    new_inner = "\n" + "\n\n".join(c.rstrip() for c in kept) + "\n"
    new_doc = doc[:start] + new_inner + doc[end:]
    changed = new_doc != doc

    print(f"Gigs im Kalender: {len(gigs)}")
    print("Neu: " + (", ".join(added) if added else "keine"))
    print("Entfernt (vergangen, Cleanup): " + (", ".join(past) if past else "keine"))
    print("Entfernt (automatische Karten ohne Kalendertermin): " + (", ".join(removed) if removed else "keine"))
    if unmatched_manual:
        print("Hinweis, händische Karten ohne passenden Kalendertermin: " + ", ".join(unmatched_manual))
    print("Geändert: " + ("ja" if changed else "nein"))
    if changed and not dry:
        SHOWS.write_text(new_doc, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
