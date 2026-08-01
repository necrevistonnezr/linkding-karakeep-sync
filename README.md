# linkding ↔ Karakeep Sync

Synchronisiert [linkding](https://github.com/sissbruecker/linkding) und
[Karakeep](https://github.com/karakeep-app/karakeep): Lesezeichen, Tags und
**alle** gespeicherten SingleFile-HTML-Archive – aktive wie archivierte.

Zwei Betriebsarten:

| Befehl | Richtung | Wofür |
|---|---|---|
| `ldkk sync` | linkding → Karakeep | **Erstbefüllung.** linkding ist die Quelle der Wahrheit, in Karakeep wird nichts gelöscht. |
| `ldkk mirror` | linkding ↔ Karakeep | **Laufender Abgleich**, wenn einmal alles drüben ist. Beidseitig. |

Die Reihenfolge ist wichtig: erst `sync`, bis alles in Karakeep ist, danach nur
noch `mirror`. Der Mirror weigert sich, versehentlich massenhaft Lesezeichen
anzulegen (siehe `--max-new`).

---

## Was übertragen wird

| linkding | Karakeep | `sync` | `mirror` |
|---|---|---|---|
| `url` | `content.url` | → | Zuordnung, nicht geändert |
| `title` (sonst `website_title`) | `title` | → | ↔ |
| `notes` | `note` | → | ↔ |
| `description` | `content.description` | → | → (best effort) |
| `date_added` | `createdAt` | → | – |
| `tag_names` | Tags | → nur additiv | ↔ inkl. Entfernen |
| `is_archived` | `archived` | → | ↔ |
| Assets (`text/html`) | `precrawledArchive` + `userUploaded` | → alle Versionen | ↔ |
| Assets (`application/pdf`) | `userUploaded` | → | → |

Nicht übertragen (kein Gegenstück in der Karakeep-API): `unread`, `shared`,
`web_archive_snapshot_url`.

Jedes gespiegelte Feld ist bewusst **1:1** zugeordnet. linkdings `description`
und `notes` werden *nicht* zusammengefasst – zusammengefaltet ließe sich das
beim Zurückschreiben nicht mehr trennen. `description` ist in beiden Systemen
die Zusammenfassung der Website, `notes`/`note` der handgeschriebene Text.

### SingleFile-Archive

linkding speichert pro Lesezeichen beliebig viele HTML-Archive – die aus der
[SingleFile-Browser-Extension](https://linkding.link/archiving/#using-the-singlefile-browser-extension)
(`asset_type: upload`) und die, die linkding selbst per SingleFile-CLI anlegt
(`asset_type: snapshot`). Beide werden übernommen.

* Das **neueste** HTML-Archiv wird als `precrawledArchive` angehängt. Das ist
  das Archiv, das Karakeep in der Leseansicht rendert – und es sorgt dafür, dass
  Karakeeps Crawler die Live-URL **gar nicht erst abruft**: Titel, Beschreibung
  und Lesetext kommen direkt aus dem SingleFile-Snapshot. Tote Links
  funktionieren dadurch weiterhin.
* **Ältere** Versionen werden als `userUploaded` angehängt. Nur dieser Typ zeigt
  in Karakeeps Anhangsliste den Dateinamen an, deshalb sind die Versionen dort
  am vorangestellten Datum unterscheidbar: `2024-03-15_artikel_ld1234.html`.
* Taucht bei einem späteren Lauf eine **neuere** Version auf, wird sie zum
  gerenderten Archiv befördert. Die bisherige wird vorher als normaler Anhang
  gesichert, weil Karakeeps Replace-Operation das alte Asset löscht.

Der Suffix `_ld<id>` im Dateinamen ist der Abgleichsschlüssel: daran erkennt ein
erneuter Lauf, was schon drüben ist – auch ohne lokale State-Datenbank.

### Tags

Bei `sync` werden Tags **nur hinzugefügt**, nie entfernt. Das schützt Tags, die
in Karakeep entstanden sind (z. B. KI-generierte). Ein in linkding entfernter Tag
bleibt in Karakeep also bestehen.

Bei `mirror` wird die Tag-Menge beidseitig abgeglichen: was auf einer Seite
hinzukommt, kommt auf der anderen dazu; was auf einer Seite entfernt wird,
verschwindet auch drüben. **Ausgenommen sind KI-Tags**: Karakeep vermerkt pro
Tag, ob ein Mensch oder die KI ihn vergeben hat (`attachedBy`). KI-Tags gehen nie
nach linkding und werden nie entfernt.

---

## Voraussetzungen

* Python ≥ 3.10
* Ein linkding-API-Token: *Settings → Integrations → REST API*
* Ein Karakeep-API-Token: *Settings → API Keys*, mit Lese-/Schreibrechten für
  Bookmarks, Tags und Assets
* Auf der Karakeep-Instanz genug Spielraum bei `MAX_ASSET_SIZE_MB`
  (Standard: 50). SingleFile-Archive sind oft mehrere MB groß; alles darüber
  lehnt Karakeep mit HTTP 413 ab. Unter Cloudron lässt sich die Variable in den
  App-Einstellungen setzen.

## Installation

```bash
git clone https://github.com/necrevistonnezr/linkding-karakeep-sync.git
```

```bash
cd linkding-karakeep-sync && python3 -m venv .venv && .venv/bin/pip install -e .
```

Alternativ mit `uv`:

```bash
uv venv && uv pip install -e .
```

## Konfiguration

```bash
cp .env.example .env
```

Dann `.env` ausfüllen (die Datei ist git-ignoriert):

```
LINKDING_URL=https://linkding.example.com
LINKDING_TOKEN=...
KARAKEEP_URL=https://karakeep.example.com
KARAKEEP_TOKEN=...
```

Alle Werte lassen sich auch als echte Umgebungsvariablen setzen; die haben
Vorrang vor der `.env`.

---

## Nutzung

Verbindung und Tokens prüfen:

```bash
.venv/bin/python -m ldkk check
```

Trockenlauf – zeigt, was passieren würde, schreibt nichts:

```bash
.venv/bin/python -m ldkk sync --dry-run --limit 20
```

Erster echter Testlauf mit wenigen Lesezeichen:

```bash
.venv/bin/python -m ldkk sync --limit 5
```

Vollständiger Sync:

```bash
.venv/bin/python -m ldkk sync
```

Stand der lokalen State-Datenbank ansehen (inklusive übersprungener Archive):

```bash
.venv/bin/python -m ldkk status
```

### Nützliche Optionen

| Option | Wirkung |
|---|---|
| `--dry-run` | Nichts schreiben, nur berichten |
| `--limit N` | Nach N Lesezeichen aufhören |
| `--only active\|archived\|both` | Nur einen Bereich syncen (Standard: `both`) |
| `--archive-mode all\|latest\|none` | Alle Archivversionen (Standard), nur die neueste, oder gar keine |
| `--modified-since 2026-01-01T00:00:00Z` | Nur seitdem geänderte Lesezeichen |
| `--max-asset-mb 40` | Größere Archive überspringen statt am 413 zu scheitern |
| `--fail-fast` | Beim ersten Fehler abbrechen statt weiterzumachen |
| `--log-level DEBUG` | Ausführliche Ausgabe |

### Wiederholbarkeit

Der Sync ist idempotent und unterbrechbar. Ein zweiter Lauf legt nichts doppelt
an und lädt nichts erneut hoch. Nach Strg-C einfach denselben Befehl nochmal
starten.

`state.sqlite3` ist nur ein Cache, keine Quelle der Wahrheit – gelöscht wird der
Sync nur langsamer, nicht falsch: Lesezeichen werden über Karakeeps `check-url`
wiedergefunden, Archive über den `_ld<id>`-Marker im Dateinamen.

Für einen laufenden Abgleich reicht danach ein inkrementeller Lauf, z. B.
täglich per cron:

```bash
cd /pfad/zu/linkding-karakeep-sync && .venv/bin/python -m ldkk sync --modified-since "$(date -u -v-2d +%Y-%m-%dT%H:%M:%SZ)"
```

Ohne `--modified-since` ist ein voller Lauf ebenfalls unproblematisch, dauert
aber länger, weil jedes Lesezeichen einmal gegen Karakeep geprüft wird.

---

## Der Two-way-Sync: `ldkk mirror`

Erst prüfen, was passieren würde – der Trockenlauf schreibt nichts:

```bash
.venv/bin/python -m ldkk mirror --dry-run
```

Dann echt:

```bash
.venv/bin/python -m ldkk mirror
```

### Wie entschieden wird, was wohin fließt

Zeitstempel taugen dafür nicht: Karakeeps Crawler fasst Datensätze von selbst
an, und linkding aktualisiert `date_modified` schon beim Hochladen eines Assets.
Stattdessen merkt sich der Mirror pro Lesezeichen die Werte, auf die sich beide
Seiten zuletzt geeinigt haben, und vergleicht dagegen (Dreiwege-Abgleich):

| Seit dem letzten Lauf geändert | Ergebnis |
|---|---|
| nur in linkding | wird nach Karakeep geschrieben |
| nur in Karakeep | wird nach linkding geschrieben |
| beide, auf denselben Wert | nichts zu tun |
| **beide, unterschiedlich** | **Konflikt: beide Seiten bleiben unangetastet, wird am Ende gemeldet** |

Beim allerersten Abgleich eines Paares gibt es noch keine gemeinsame Basis. Dann
gilt: ist ein Textfeld auf einer Seite leer, gewinnt die gefüllte Seite (etwas zu
übernehmen kann nichts zerstören). Sind beide gefüllt und verschieden, ist es ein
Konflikt. Für `archived` gilt das nicht – `false` heißt „nicht archiviert", nicht
„unbekannt".

Ein gemeldeter Konflikt bleibt bestehen, bis du ihn auf einer Seite auflöst; bis
dahin wird er bei jedem Lauf erneut gemeldet.

### Was der Mirror nie tut

* **Löschen.** Verschwindet ein Lesezeichen auf einer Seite, bleibt es auf der
  anderen und wird nur aufgelistet.
* **Bei Konflikten raten.** Siehe oben.
* **Massenhaft anlegen.** Würde ein Lauf mehr als `--max-new` (Standard: 50)
  Lesezeichen neu erzeugen, bricht er ab. Das ist der Schutz davor, `mirror`
  versehentlich vor Abschluss der Erstbefüllung zu starten. Ist die Zahl korrekt,
  einfach `--max-new <zahl>` mitgeben.

### Doppelte URLs

linkding hält `/pfad` und `/pfad/` auseinander und erlaubt sogar exakt doppelte
Lesezeichen – Karakeep fasst beides zu einem zusammen. Mehrere linkding-Einträge
können also auf dasselbe Karakeep-Lesezeichen zeigen. Gespiegelt wird dann nur
der Eintrag mit der niedrigsten linkding-ID; die anderen erscheinen unter
„skipped". Sonst würden sie sich bei jedem Lauf gegenseitig überschreiben.

### Optionen

| Option | Wirkung |
|---|---|
| `--dry-run` | Nichts schreiben, nur berichten |
| `--max-new N` | Abbrechen, wenn mehr als N Lesezeichen neu entstünden (Standard: 50) |
| `--no-archives` | Nur Lesezeichen, Metadaten und Tags, keine Archive |
| `--max-asset-mb` | Größere Archive überspringen |
| `--fail-fast` | Beim ersten Fehler abbrechen |

---

## Was der erste Lauf auf der Karakeep-Seite auslöst

Für jedes neue Lesezeichen legt Karakeep einen Crawl-Job an – allerdings mit
`crawlPriority: low` und, weil das Archiv gleich beim Anlegen mitgeliefert wird,
**ohne** Netzwerkzugriff auf die Originalseite. Karakeep parst stattdessen den
SingleFile-Snapshot. Je nach Anzahl der Lesezeichen kann die Job-Queue trotzdem
eine Weile beschäftigt sein; das läuft im Hintergrund weiter, auch wenn das
Skript längst fertig ist.

## Grenzen und Fehlerfälle

* **HTTP 413** – Archiv größer als `MAX_ASSET_SIZE_MB` auf der Karakeep-Seite.
  Entweder dort erhöhen oder mit `--max-asset-mb` sauber überspringen; die
  übersprungenen Archive stehen danach in `ldkk status`.
  Achtung: die Größe, die linkding im API meldet (`file_size`), ist die
  **komprimierte** Größe auf der Platte. Ein Snapshot mit gemeldeten 1,8 MB kann
  entpackt 3,1 MB haben – und genau das schickt der Sync an Karakeep. Deshalb
  greift `--max-asset-mb` erst nach dem Download, auf der echten Größe.
* **Fehlgeschlagene Lesezeichen** stoppen den Lauf nicht. Am Ende erscheint eine
  Zusammenfassung, der Exit-Code ist dann `1`.
* **Umbenennungen in Karakeep**: Wird der Dateiname eines Archivs in Karakeep
  geändert, geht der `_ld<id>`-Marker verloren und der nächste Lauf lädt die
  Version erneut hoch.
* **Gelöschte linkding-Lesezeichen** werden in Karakeep nicht gelöscht.

## Entwicklung

```bash
.venv/bin/pip install -e ".[dev]" && .venv/bin/python -m pytest -q
```

Die Tests laufen gegen In-Memory-Doubles beider APIs (`tests/conftest.py`), die
auch die Eigenheiten nachbilden, auf die sich der Sync verlässt – etwa dass
Karakeep beim Ersetzen eines Assets das alte löscht und dass `source: "import"`
ein bestehendes Lesezeichen unangetastet zurückgibt, statt es zu entarchivieren.

### Aufbau

```
ldkk/
  __main__.py   CLI
  config.py     .env + Umgebungsvariablen
  linkding.py   linkding-REST-Client (nur lesend)
  karakeep.py   Karakeep-v1-Client
  state.py      SQLite-State (Cache, wiederherstellbar)
  sync.py       Sync-Logik
  util.py       Retries, Logging, Dateinamen-Schema
```

---

## Changelog

Format nach [Keep a Changelog](https://keepachangelog.com/de/1.1.0/),
Versionierung nach [SemVer](https://semver.org/lang/de/).

### [1.1.0] – 2026-08-01

Zwei-Wege-Abgleich als `ldkk mirror`.

#### Hinzugefügt

* `ldkk mirror`: bidirektionaler Abgleich von Lesezeichen, Metadaten, Tags und
  SingleFile-Archiven. `ldkk sync` bleibt unverändert die Erstbefüllung.
* Dreiwege-Abgleich gegen die zuletzt übereinstimmenden Werte statt gegen
  Zeitstempel – die sind unbrauchbar, weil beide Systeme Datensätze auch ohne
  Zutun des Nutzers anfassen.
* Konflikte werden gemeldet und lassen beide Seiten unangetastet; Löschungen
  werden gemeldet und nie gespiegelt.
* Tags gleichen sich beidseitig ab, inklusive Entfernen. Von Karakeeps KI
  vergebene Tags (`attachedBy: ai`) bleiben davon ausgenommen.
* In Karakeep angelegte Lesezeichen und dort gespeicherte SingleFile-Archive
  (`precrawledArchive`) wandern nach linkding. Screenshots, Banner und die
  HTML-Extraktion des Crawlers bleiben außen vor.
* `--max-new` bricht ab, bevor versehentlich massenhaft Lesezeichen entstehen.

#### Geändert

* **Feldzuordnung.** `description` und `notes` werden nicht mehr in Karakeeps
  `note` zusammengefasst. Ab jetzt gilt `notes ↔ note` und
  `description → content.description`. Zusammengefaltet ließe sich das beim
  Zurückschreiben nicht mehr trennen.
  Der erste `mirror`-Lauf erkennt die alte, zusammengefaltete Form und räumt sie
  auf: die Notiz wird auf `notes` zurückgesetzt und der Text – falls Karakeep
  noch keine eigene Beschreibung hat – in `content.description` übernommen, damit
  er auf keiner Seite verschwindet.

#### Behoben

* Mehrere linkding-Lesezeichen, die auf dasselbe Karakeep-Lesezeichen zeigen
  (`/pfad` vs. `/pfad/`, echte Dubletten), überschrieben sich in `sync` bei jedem
  Lauf gegenseitig Titel und Notiz. Jetzt gewinnt der Eintrag mit der
  niedrigsten linkding-ID, die übrigen werden gemeldet.

### [1.0.1] – 2026-08-01

Korrekturen aus dem ersten Lauf gegen die echten Instanzen.

#### Behoben

* Dateiendung wird jetzt aus dem Content-Type abgeleitet statt aus dem
  Anzeigenamen. linkding nennt seine eigenen Captures „HTML snapshot from
  01.08.2026“ – die Jahreszahl am Ende wurde vorher als Dateiendung gelesen, und
  die Archive landeten als `….2026` in Karakeep.
* Ein Archiv oberhalb des Größenlimits wurde zweimal von linkding geladen (beim
  Vorbereiten des Lesezeichens und noch einmal im Asset-Durchlauf) und doppelt
  als übersprungen gezählt.
* `--state`, `--env-file` und `--log-level` funktionieren jetzt auf beiden Seiten
  des Unterbefehls. Vorher wurden sie stillschweigend verworfen, wenn sie hinter
  `sync` standen.

### [1.0.0] – 2026-08-01

Erste Version.

#### Hinzugefügt

* Einweg-Sync linkding → Karakeep für Lesezeichen, Tags und SingleFile-Archive.
* Aktive und archivierte Lesezeichen werden erfasst und landen im jeweils
  passenden Bereich in Karakeep.
* Alle gespeicherten HTML-Archivversionen pro Lesezeichen werden übertragen; die
  neueste wird als `precrawledArchive` gerendert, ältere als benannte Anhänge
  erhalten.
* Archive werden beim Anlegen des Lesezeichens mitgegeben, sodass Karakeeps
  Crawler die Originalseite nicht abrufen muss.
* Idempotente, unterbrechbare Läufe: Abgleich über Karakeeps `check-url` und
  über den `_ld<id>`-Marker im Dateinamen, gestützt durch eine SQLite-State-DB.
* Beförderung neuerer Archivversionen bei Folgeläufen, mit Sicherung der
  bisherigen Version vor Karakeeps löschendem Replace.
* CLI mit `check`, `sync` und `status`; `--dry-run`, `--limit`, `--only`,
  `--archive-mode`, `--modified-since`, `--max-asset-mb`, `--fail-fast`.
* Retries mit exponentiellem Backoff für 429/5xx und Netzwerkfehler.
* Archive oberhalb des Größenlimits werden übersprungen und protokolliert statt
  den Lauf abzubrechen.
