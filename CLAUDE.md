# CLAUDE.md

## Teil 1 — Portfolio-Konventionen

### Vor der Arbeit

Klon-Aktualität prüfen — Standard-Branch ermitteln, nicht `main` annehmen:

```bash
B=$(git ls-remote --symref origin HEAD | sed -n 's|^ref: refs/heads/\([^[:space:]]*\).*|\1|p')
git fetch origin "${B:?Standard-Branch nicht ermittelbar}" &&
  git rev-list --count HEAD..FETCH_HEAD
```

Drei Server im Portfolio heissen ihren Standard-Branch `master`
(`openlex-mcp`, `swiss-courts-mcp`, `swisstopo-mcp`); dort scheitert ein fest
verdrahtetes `origin/main` mit «couldn't find remote ref main». Wer das für ein
Netzproblem hält, arbeitet weiter auf genau dem veralteten Klon, vor dem dieser
Absatz warnt. Den `:?`-Schutz nicht weglassen: Bei leerem `B` fetcht git still
den Remote-HEAD und endet mit 0.

Ein veralteter Klon erzeugt eine rote CI, deren Ursache nicht im Diff steht.
Am 3.8.2026 zweimal passiert — beide Male fehlten genau die Commits, die
das Gate einführten, an dem der Branch scheiterte.

In *diesem* Repo läuft die Prüfung seit PR #46 automatisch: der SessionStart-Hook
`.claude/hooks/session-start.sh` meldet den Rückstand beim Sessionstart und
schweigt bei 0. Er ersetzt den Befehl oben nicht, sondern erinnert daran — er
blockiert nie und schweigt deshalb auch, wenn Netz, Remote oder Default-Branch
nicht zu ermitteln sind. In den übrigen Servern des Portfolios gibt es ihn noch
nicht; dort bleibt es Handarbeit. Begründung und Zusicherungen:
`.claude/hooks/README.md`.

Gates lokal fahren, mit der GEPINNTEN ruff-Version aus der CI. Eine andere
Version meldet Abweichungen, die niemand verursacht hat.

### Tests

Gegenprobe ist Pflicht. Ein Test, der grün bleibt, wenn man die
Implementierung entfernt, prüft nichts. Jede neue Zusicherung einzeln
neutralisieren und zeigen, dass genau die zugehörigen Tests fallen.

Zwei Fallen, die beide grün blieben:

- Eine Fake-Uhr, die nur beim Schlafen vorrückt, kann eine Zusicherung über
  echte Zeit nicht widerlegen.
- `monkeypatch.setattr(modul.asyncio, "sleep", ...)` greift ins Modul
  `asyncio` selbst und entschärft die Mechanik im ganzen Prozess. Patche
  einen Modul-Alias (`_sleep = asyncio.sleep`), nicht das fremde Modul.

Handgeschriebene Fixtures kodieren die Annahme des Autors und können sie
nicht widerlegen. Mindestens eine aufgezeichnete Antwort pro externem
Endpunkt, mit Aufnahmedatum.

### Wenn etwas rot ist

Roter Live-Test: erst die Quelle abfragen, dann einordnen. Nicht aus der
Fehlermeldung schliessen. Am 3.8.2026 hiess "nicht gefunden" nicht, dass der
Datensatz weg war, sondern dass die Quelle die Schreibweise ihrer Kopfzeile
gewechselt hatte — vier von sechs Datensätzen produktiv kaputt, alle
Unit-Tests grün.

**Ein 4xx ist kein Nein.** Am 29.8.2026 antwortete `past-publications` in
`swiss-procurement-mcp` auf jede Publikation mit Losen mit HTTP 400. Daraus war
geschlossen worden, die Quelle verweigere diese Auskunft; der Befund stand
datiert im Fixture-Nachweis, ein Test bestätigte ihn, alles blieb grün. Die
Spec desselben Endpunkts führt einen als *optional* deklarierten Parameter
`lotId` — für Publikationen mit Losen ist er Pflicht. Mit ihm antwortet
dieselbe Publikation mit 200. Ein Projekt trug sieben Vorgängerpublikationen,
die der Server als «Quelle nicht erreichbar» wegwarf.

Drei Handgriffe daraus:

- **Die Parameterliste der Spec durchgehen, bevor ein Statuscode eingeordnet
  wird.** «Optional» heisst dort oft «optional für die Mehrheit».
- **Einer deterministischen Absage keinen Wiederholungsrat geben.** «Nicht
  erreichbar, bitte später erneut» ist bei einem 400 falsch und liest sich für
  das Modell wie eine Störung. Den Status mitführen und den fehlenden
  Parameter benennen — den Status, nicht den Antwortkörper.
- **Beide Antworten aufzeichnen, mit und ohne den Parameter.** Eine
  Aufzeichnung nur des Fehlschlags kann nicht zeigen, dass er vermeidbar war;
  dass nur der 400er aufgezeichnet war, ist der Grund, warum der falsche
  Befund nicht auffiel.

**Und ein 403 ist gar keine Auskunft.** Am 29.8.2026 sollten für 42 Repos die
Dependabot-Labels nachgemessen werden. Alle 13 Abfragen des ersten Stapels
kamen zurück als:

```
Failed to find label: API rate limit already exceeded for user ID 8864492.
```

Der gefährliche Teil steht vorn: Das Werkzeug verpackt eine Sperre als
Fund-Fehlschlag. Wer die Zeile überfliegt oder nur auf ein leeres Ergebnis
prüft, zählt 39 Repos als «Label fehlt» und hat seine eigene Erschöpfung
gemessen. Das Limit hängt am Konto, nicht am Repo — derselbe Vormittag hatte
es mit 42 eröffneten und 42 gemergten PRs verbraucht.

Das ist der Absatz darüber, andersherum gelesen: dort war ein 400 eine echte,
wiederholbare Antwort und galt als Störung; hier ist eine Störung als Antwort
verpackt. Entscheidend ist nie der Statuscode, sondern ob die Quelle überhaupt
geantwortet hat.

- **Positivkontrolle im selben Repo.** Ein «nicht gefunden» wird erst dadurch
  zur Messung, dass eine gleichzeitige Abfrage etwas findet.
- **Die Messung entlang der Sperre teilen.** `raw.githubusercontent.com` ist
  ein CDN und nicht die REST-API. Um 11:19:27 UTC lieferte es für
  `register-mcp` HTTP 200, während die Label-Abfrage desselben Repos in
  derselben Minute die Sperre meldete. Alle 42 `dependabot.yml` kamen so
  durch, während die Label-Hälfte stand.
- **Am Token vorbei geht es nicht.** Beide Umwege enden am Agent-Proxy, und
  jeder mit einer eigenen irreführenden Begründung. `api.github.com` ohne
  Zugangsdaten:

  ```
  GitHub access is not enabled for this session. An org admin must connect
  the Claude GitHub App for this organization.
  ```

  Das ist keine Aussage über die Organisation, sondern das, was ohne Token
  kommt. Wer ihr folgt, sucht einen Admin für ein Problem, das keiner hat.
  Die HTML-Seite `github.com/<owner>/<repo>/labels` fällt ebenfalls, aber
  anders:

  ```
  This GitHub API path is not available: sessions are bound to their
  configured repositories. Use repository-scoped endpoints
  (repos/{owner}/{repo}/...).
  ```

  Der Proxy behandelt also auch `github.com` als API-Pfad; die zweite Meldung
  klingt nach einem Scope-Problem und ist doch nur dieselbe Sackgasse. Den
  Token aus der Umgebung in einen curl-Header zu setzen, blockiert der
  Klassifikator. Ob es überhaupt hülfe, ist offen: die Sperre nennt ein
  Nutzerkonto, und ob der Token zu diesem gehört, wurde nie geprüft.
- **Die Sperre gilt nicht dem Dienst, sondern dem Zugangspfad.** Unmittelbar
  nachdem eine Abfrage der Checks eines PR sauber durchlief, meldete die
  Label-Abfrage weiter die Sperre. Von einem blockierten Werkzeug also nicht
  auf «GitHub ist zu» schliessen — und umgekehrt eine gelungene Abfrage nicht
  als Entwarnung für die gesperrte nehmen.

Wann die Sperre fällt, geben diese Beobachtungen nicht her. Die Meldung nennt
keinen Zeitpunkt, und die `X-RateLimit`-Kopfzeilen sind hinter dem Proxy nicht
zu sehen. Belegt sind drei gesperrte Zeitpunkte — 11:14, 11:16 und 11:19 UTC.
Wer daraus eine Dauer macht, hat sie erfunden.

**Und eine Drosselung ist keine Drift.** Am 13.9.2026 war der geplante
Live-Lauf rot (Lauf 34751511658): `test_live_arxiv_latest` und
`test_live_arxiv_search` fielen mit `JSONDecodeError`, weil unter dem
erwarteten JSON `[arXiv] Error: Request timed out.` bzw. `[arXiv] Error:
TimeoutError: ` stand. Der Lauf eröffnete Issue #68 mit dem vorformulierten
Satz, eine rote Zusicherung heisse meist, die Quelle habe ihr Schema
gewechselt. Genau der war hier falsch.

Die Quelle abgefragt, statt aus der Meldung zu schliessen: `export.arxiv.org`
lässt die Anfrage stehen und antwortet dann mit `429 Rate exceeded.` — ohne
`Retry-After`, `content-type: text/html`, vierzehn Byte Körper. Gemessen
wurden 16 s, 16 s und 46 s bis zur Antwort; ein gelungener Aufruf brauchte
kalt 27 s und danach 0,4 s und 0,17 s. Das Zeitbudget des Servers ist 25 s
(`RETRY_TOTAL_BUDGET`), der Einzelversuch 20 s — beide laufen ab, bevor die
429 eintrifft, und übrig bleibt ein Timeout. Das Schema war unverändert: ein
paralleler 200er lieferte einen gewöhnlichen Atom-Feed mit drei `<entry>`.

**Nicht gemessen** ist, dass der Runner dieselbe 429 sah. Sein Log zeigt nur
`ReadTimeout` und `TimeoutError` — die 429 kam dort nie innerhalb des Budgets
an. Dieselbe Klasse, nicht derselbe Beleg; wer daraus «in der CI war es auch
das Rate-Limit» macht, hat es erfunden.

Drei Handgriffe daraus:

- **Wer nicht geantwortet hat, sagt nichts über sein Schema.** Ein stummer
  Fehlschlag als Drift-Befund zu buchen, öffnet ein Issue über eine
  Veränderung, die niemand gesehen hat. `scripts/classify_live_run.py` kennt
  dafür seit diesem Vorfall einen dritten Ausgang: Tragen *alle* Fehlschläge
  den Marker, den `_live_json` in `tests/test_server.py` setzt, ist der Lauf
  `unknown` — rot wie zuvor, aber ohne Drift-Behauptung und ohne den
  Drift-Thread anzufassen.
- **Die Grenze läuft nicht am Statuscode entlang.** Timeout, 429 und 5xx
  hätten nichts über die *Form* der Daten sagen können, also sind sie
  `unknown`. Ein 403 oder 404 dagegen *ist* eine Veränderung und bleibt ein
  Befund — sonst deckt die neue Milde genau den Fall zu, für den der Melder da
  ist. Und sobald eine einzige Zusicherung über echte Daten fällt, ist der
  ganze Lauf wieder `finding`: ein gleichzeitiger Netzausfall darf einen
  echten Befund nicht verschlucken.
- **Ein Rat, der auf die falsche Quelle zeigt, ist teurer als gar keiner.**
  `_handle_error` hängte an jeden 429 und 403 «For GitHub, set GITHUB_TOKEN» —
  auch an die von arXiv, das nach IP drosselt und wo kein Token etwas anhebt.
  Dieselbe Sorte Fehlleitung wie die Meldung über den fehlenden
  Organisations-Admin weiter oben: Sie schickt den Leser eine Einstellung
  suchen, die es für sein Problem nicht gibt.

Zwei Kleinigkeiten, die derselbe Lauf sichtbar machte. `asyncio.timeout` wirft
das **eingebaute** `TimeoutError`, und das ist mit `httpx.TimeoutException`
nicht verwandt — das eigene Zeitbudget fiel deshalb in den generischen Zweig
und kam als `[arXiv] Error: TimeoutError: ` beim Modell an, mit nichts hinter
dem Doppelpunkt. Dass genau die Ausfall-Ausnahmen ein leeres `str()` tragen,
steht in der Retry-Schleife seit je als Kommentar; `_handle_error` hatte den
Rückfalltext trotzdem nicht. Ein Hinweis, den eine Datei über sich selbst
notiert hat, wirkt nicht von allein zwanzig Zeilen weiter.

**Nachtrag 14.9.2026: der Wächter traf den Falschen.** Der nächste geplante
Lauf (34834479172) zeigte, dass die Einordnung greift — `state=unknown` statt
`finding`, kein Drift-Issue mehr. Er meldete aber **drei** Fehlschläge statt
zwei, und der dritte war hausgemacht: `test_live_digest`.

`tech_signal_digest` fächert über alle Quellen zugleich auf und meldet eine
ausgefallene als `degraded_sources`, statt selbst zu scheitern — genau dafür
ist er gebaut. Sein JSON trägt den Fehlertext der ausgefallenen Quelle dann im
Feld `sources.arxiv.error`. Die erste Fassung von `_fail_if_stumm` prüfte per
Teilstring über die ganze Antwort und traf ihn dort. Ein einwandfrei
arbeitender Digest zählte so als stumme Quelle.

Der Schaden wäre nicht die rote Zahl gewesen, sondern der stille Umbau:
`test_live_digest` hätte nie wieder Drift finden können, solange irgendeine
Quelle langsam ist. Ein Test, der bei jeder Drosselung vorher abbiegt, prüft
den Vertrag nicht mehr — dieselbe Klasse wie der Melder, den er reparieren
sollte, nur eine Ebene tiefer.

Zwei Handgriffe daraus:

- **Ein Envelope ist die ganze Antwort, nie ein Schnipsel darin.** `_handle_error`
  gibt immer eine nackte Zeile zurück, die mit `[Quelle] Error:` oder `Error:`
  beginnt, und nie JSON. Daran wird verankert geprüft, nicht per `in`. Wer den
  Fehlertext einer Quelle sucht, findet ihn sonst auch in jeder Antwort, die
  ihn bloss *berichtet*.
- **Eine Zusicherung, die nur in der Prosa steht, ist keine.** Im selben Zug
  fiel auf, dass der Kommentar über der Envelope-Liste 5xx als stumm führte,
  der Code aber nicht: `_handle_error` hat dafür keinen eigenen Envelope,
  alles ausser 429 und 403 fällt in `Error: HTTP {code}`. Dort steckt auch
  400, 404 und 422 — die bleiben ein Befund —, also muss der Bereich geprüft
  werden und nicht der Text.

Belegt ist die Korrektur nicht am Unit-Test allein: arXiv drosselte am selben
Tag weiter (429 nach 15,6 s, 46,9 s und 26,3 s), und unter genau dieser
Bedingung läuft `test_live_digest` jetzt grün, mit
`degraded_sources: ['arxiv', 'github']` in der Antwort.

**Nachtrag 15./27.9.2026: die Quelle nicht sechsmal fragen.** Am 15.9. war der
Live-Lauf wieder rot — korrekt als `unknown`, ein Fehlschlag, kein falsches
Issue. Beim Nachmessen fiel ein Defekt auf, der nichts mit dem Zeitplan zu tun
hatte: `arxiv_latest` fächerte mit `asyncio.gather` eine Anfrage je Kategorie
auf, und der Aufruf über alle sechs AI-Kategorien — eine dokumentierte, gültige
Eingabe — kam als «Rate limit exceeded» mit null Papers zurück. HackerNews
hatte seit je eine Semaphore, arXiv gar nichts.

Der erste Versuch, das mit einer Drosselung zu lösen, **scheiterte an seinem
eigenen Nachweis**: Sechs Anfragen über fünf Sekunden verteilt liefen weiter in
die 429. Dazu war die Messung, auf die sich der Abstand stützte, nicht
belastbar — sie hatte viermal *dieselbe* URL geholt, und arXiv liegt hinter
Fastly; identische Abfragen erreichen den Limiter womöglich nie. Die Änderung
wurde deshalb verworfen statt mit widerlegter Begründung eingebaut.

Drei Handgriffe daraus:

- **Ein dritter Abweisungsmodus: HTTP 406 für alles.** Am 27.9. antwortete
  `export.arxiv.org` auf eine OR-Abfrage mit 406, und das sah nach «OR wird
  nicht unterstützt» aus — vier Varianten durchprobiert, alle 406. Die
  Positivkontrolle kippte den Befund: Die *einfache* Abfrage, die Minuten
  vorher 200 geliefert hatte, gab jetzt ebenfalls 406. Die 406 gehörte dem
  Zustand der Quelle, nicht der Abfrageform. Ohne die gleichzeitige Kontrolle
  wäre hier ein Fehlbefund ins Repo gewandert.
- **Die Spec lesen, statt aus Statuscodes zu schliessen.** arXivs API-Handbuch
  nennt `AND OR ANDNOT` ausdrücklich und bittet um Abstand: «we encourage you
  to play nice and incorporate a 3 second delay in your code». Sechs mal drei
  Sekunden passen nicht in das Zeitfenster des MCP-Clients — eine Anfrage
  braucht den Abstand gar nicht. Genau das macht `arxiv_latest` jetzt.
  `tech_signal_digest` fuhr die OR-Form ohnehin seit je; sie war hier also
  erprobt und nicht neu.
- **Gruppieren über ALLE Kategorien, nicht die primäre.** `cat:cs.AI` trifft
  jedes Paper, das cs.AI irgendwo führt. Wer die OR-Antwort nach
  `primary_category` sortiert, ordnet ein Paper mit primär cs.CL und
  Nebeneintrag cs.AI unter cs.CL weg — dieselben Anfragen gespart, aber eine
  andere Auswahl geliefert. Nachgeprüft an `arxiv_latest_1.xml`, wo ein
  Eintrag `stat.ML` und `cs.LG` zugleich trägt.

Gemessen am 27.9., eine Abfrage über alle sechs Kategorien, `max_results=200`:
cs.AI 95, cs.LG 68, cs.CL 53, cs.CV 51, **cs.NE 6, stat.ML 11** — und null
Papers ohne eine der angefragten Kategorien. Ein gemeinsames Fenster kann eine
kleine Kategorie also nicht bis `limit` füllen. Das weist `arxiv_latest` als
`incomplete_categories` aus, statt stillschweigend weniger zu liefern: Ohne
diesen Hinweis hält das Modell die kurze Liste für den Bestand der Quelle.

**Nachtrag 29.10./3.11.2026: ein 200 mit nichts drin.** Lauf #80
(40866137549) war rot mit `test_live_github_trending` — `assert 0 > 0`. GitHub
hatte für `topic:llm stars:>=100` eine leere Liste geliefert. Am Tag davor und
an den vier Tagen danach war derselbe Test auf demselben Commit grün, und am
3.11. standen dort 5564 Repos. Der Klassifikator buchte den Lauf als `finding`
und eröffnete Issue #83; der nächste grüne Lauf schloss es.

Ausgeschlossen ist alles, was eine Fehlerzeile erzeugt hätte: `_get` ruft
`raise_for_status()`, ein 403, 422, 429 oder 5xx und jeder Timeout wären als
`[GitHub] Error: …` angekommen statt als JSON. GitHub hat also mit 2xx
geantwortet. Einen öffentlichen Vorfall bei Search oder API führt
githubstatus.com für den Zeitpunkt nicht, nur einen bei Copilot-Agent-Sessions.

**Was GitHub geliefert hat, ist nicht gemessen — weil der Server es
wegwarf.** Die Spec der Search-API beschreibt den naheliegenden Mechanismus:
Läuft eine Abfrage zu lange, kommen die bis dahin gefundenen Treffer mit 200
und `incomplete_results: true`. `github_trending_ai` las nur `items` und
`total_count`, und der Test meldete nur `0 > 0`, nicht einmal das
`total_found`, das der Server mitlieferte. Der Lauf hatte die Information, die
ihn erklärt hätte, und hat sie verworfen.

Das ist der Absatz über die Drosselung, andersherum gelesen: dort wäre eine
Störung beinahe als Schemawechsel durchgegangen, hier ging womöglich eine
Störung als gewöhnliche Antwort durch — als 200. Der vorformulierte Satz im
Issue, die Quelle habe ihr Schema geändert, war wieder falsch.

Vier Handgriffe daraus:

- **Was die Quelle über ihre Vollständigkeit sagt, gehört in die Antwort.**
  `github_trending_ai` reicht `incomplete_results` jetzt mit einem `note` durch,
  der Digest führt ein abgeschnittenes Topic unter `incomplete_topics` —
  dasselbe Muster wie `incomplete_categories` bei arXiv, das hier fehlte. Ein
  abgeschnittenes Ergebnis wird nicht gecacht, und es ist kein Ausfall: Ein
  Digest, dessen drei Topics alle abgeschnitten sind, meldet GitHub nicht als
  gestört. Das neue Feld braucht seinen Platz im `outputSchema`, sonst scheitert
  der Aufruf — die Gegenprobe hat genau das gezeigt.
- **Ein Fehlschlag trägt die Felder, die ihn einordnen.** Der Live-Test nennt
  bei `count == 0` jetzt `total_found`, `incomplete_results` und `note`. Ein
  zweiter solcher Lauf ist in zwei Minuten eingeordnet statt gar nicht.
- **Noch keine Regel auf Verdacht.** Ob «leer und abgeschnitten» künftig
  `unknown` statt `finding` sein soll, bleibt offen, bis ein Lauf es zeigt. Ein
  einziger, nicht belegter Fall trägt keine Ausnahme im Klassifikator.
- **Eine Positivkontrolle muss denselben Weg nehmen wie die Anfrage, für die
  sie bürgt.** Am 3.11. lieferte `cat:cs.AI` mit `max_results=1` HTTP 200 nach
  0,3 s; die OR-Abfrage des Recorders lief Sekunden danach in Timeouts. Eine
  einfache, häufig gestellte Abfrage kommt bei arXiv aus dem Fastly-Cache und
  erreicht den Limiter nie — sie sagt über die gedrosselte Anfrage nichts. Das
  Gegenstück zur 406 vom 27.9.: dort kippte die Kontrolle einen Fehlbefund,
  hier hätte sie einen erzeugt.

**Nachtrag 1./7.12.2026: ein 403 von arXiv.** Lauf #113 war rot mit
`test_live_arxiv_latest` und `test_live_arxiv_search`: arXiv antwortete auf
beide Abfragen mit `403 Forbidden`. Alle anderen Quellen waren grün, der Digest
meldete arXiv als ausgefallen und lief weiter. Der Klassifikator buchte den Lauf
als `finding` und eröffnete Issue #87; der nächste Lauf war grün und schloss es.
Am 7.12. lieferten dieselben zwei URLs 200 mit `x-cache: MISS` — also vom
Ursprungsserver, nicht aus dem Fastly-Cache, und damit eine Kontrolle, die den
Weg der gescheiterten Anfrage nimmt. Das Format war unverändert.

**Warum arXiv abwies, ist nicht gemessen.** Der Server schrieb bei einem 4xx
nur den Status ins Log, nicht den Körper — und genau der hätte eine Sperre
womöglich begründet. Eine IP-Sperre gegen GitHubs geteilte Runner-Adressen
passt zum Bild, belegt ist sie nicht. Es ist der vierte Abweisungsmodus von
arXiv nach der langsamen 429, der schnellen 429 und der 406 für alles.

Die Einstufung bleibt: Ein 403 ist ein Befund, denn ein dauerhaft geschlossener
Endpunkt muss ein Issue aufmachen. Hier hat die Mechanik getan, wofür sie
gebaut ist — ein roter Lauf, ein Issue, nach einem Tag wieder zu. Eine
Ausnahme nach einem einzigen Fall wäre die Regel auf Verdacht, vor der der
Nachtrag vom 29.10. warnt.

Drei Handgriffe daraus:

- **Der Körper einer Abweisung gehört ins Log, nicht ins Modell.**
  `_handle_error` schreibt jetzt die ersten 300 Zeichen auf eine Zeile ins
  Warn-Log. Die Antwort an das Modell bleibt beim Status — ein fremder
  Fehlertext im Werkzeugergebnis liest sich wie eine Anweisung.
- **Eine Fehlerzeile scheitert mit sich selbst.** `_live_json` fing nur die
  stummen Fehlerzeilen ab; jede andere lief weiter in `json.loads` und fiel
  als `JSONDecodeError: Expecting value`. Im Bericht stand so nichts vom 403,
  die Ursache lag nur im Traceback. Jetzt scheitert der Test mit der Zeile
  selbst — ohne den Marker, ein 403 bleibt ein Befund.
- **Ein Issue sagt, was die Tests gesehen haben, nicht was sie vermuten.**
  Der vorformulierte Satz, eine rote Zusicherung heisse oft, die Quelle habe
  ihr Schema geändert, lag in allen vier Issues bis hierher daneben (#32 ein
  eigener Abfragefehler, #68 eine Drosselung, #83 eine leere Antwort, #87 ein
  einmaliger 403). Den Text schreibt jetzt `classify_live_run.py --issue-body`:
  jeder gefallene Test mit der ersten Zeile seiner Meldung, wörtlich.

**Dieselbe Falle bei einer Konfigurationsoption: die Vorgabe lesen, bevor man
einen Schlüssel für wirkungslos hält.** Am 29.8.2026 fielen die
`labels:`-Zeilen aus den `dependabot.yml` des Portfolios, begründet mit
«Dependabot legt Labels nicht an». Eine Messung danach zeigte, dass
`dependencies` in 36 von 42 Repos sehr wohl existiert, 35 davon mit GitHubs
Standardbeschreibung. Das las sich zuerst wie ein Beleg, dass die Aktion
falsch war.

Die Optionsreferenz kehrt es um:

```
Dependabot creates these default labels automatically, as necessary in
your repository.

If you define more than one package manager, an additional label for the
ecosystem or language is added to each pull request.

The labels specified are used instead of the default labels.
```

Ohne `labels:` vergibt Dependabot also `dependencies` — und, sobald mehr als
ein Paketmanager deklariert ist, zusätzlich ein Ökosystem-Label — und legt sie
selbst an; eine eigene Liste **ersetzt** diesen Satz, und «if any of these
labels is not defined in the repository, it is ignored». Die Zeile war nicht
wirkungslos — sie tauschte einen sich selbst pflegenden Vorgabesatz gegen eine
starre Liste.

**Die Bedingung nicht weglassen.** Bei nur einem Paketmanager steht das
Ökosystem-Label gar nicht zu; wer es dort trotzdem erwartet, schreibt genau
den Fehlbefund auf, gegen den dieser Abschnitt geschrieben ist — der Abschnitt
liefe an sich selbst vorbei. Im Portfolio deklariert jede `dependabot.yml`
zwei (`pip` und `github-actions`), die Bedingung ist hier also überall
erfüllt; anderswo nicht unbedingt. Aufgefallen ist die fehlende Bedingung
nicht beim Schreiben, sondern durch einen Codex-Review auf
`swiss-environment-mcp` PR #113 — vierzehn Sekunden vor dem Merge desselben
PR.

Was das kostet, ist an `openlex-mcp` gemessen: zwei Ökosysteme deklariert,
also stünden `dependencies` **und** ein Ökosystem-Label zu; vorhanden ist nur
das erste, `github-actions` und `github_actions` fehlen beide (Kontrolle `bug`
vorhanden). `register-mcp` ist die Gegenprobe: dort existieren alle vier
deklarierten Namen mit handgeschriebener Beschreibung, die Liste ist gewollt
und vollständig.

**Dreimal falsch eingeordnet, in drei Richtungen.** Erst die Zeile für bloss
wirkungslos gehalten. Dann die gefundenen Labels für einen Widerspruch. Dann,
auf denselben Fund gestützt, einen richtigen PR geschlossen mit dem Argument,
das Label existiere ja — obwohl es existiert, *weil* die Vorgabe es anlegt.
Der dritte Fehler ist der teuerste, weil er wie eine Messung aussah.

Was die Messung **nicht** hergibt: wer die 36 Labels angelegt hat. Die
Referenz sagt, Dependabot tue es; die Objekt-IDs liegen aber so dicht
beieinander, dass sie eher aus einem Stapellauf stammen. Beides passt zum
Befund, keines ist belegt — die Herkunft blieb ungemessen.

Beim Aufräumen gilt deshalb dieselbe Frage wie bei `lotId`: Was ist die
*Vorgabe*, wenn man das Ding weglässt — nicht bloss, ob der aktuelle Wert
etwas bewirkt.

**`results[0]` ist nur so verlässlich wie die Zusicherung danach.** Pinnt die
Abfrage einen bekannten Datensatz, ist der erste Treffer eine Drift-Wache und
in Ordnung. Hängt die Zusicherung dagegen davon ab, *welche* Variante die
Quelle heute zuoberst hat, prüft der Test den Tag: am 25.8.2026 rot, weil die
neueste Zürcher Publikation zufällig Lose hatte, am 26.8. grün, ohne dass sich
etwas geändert hätte. Den Fall gezielt wählen und beide Zweige fahren.

PR ohne jeden Check ist selten ein Repo ohne CI, meistens ein
Merge-Konflikt: GitHub berechnet dafür keinen Merge-Commit und startet nichts.

**Bei einem blockierten PR nennt der Merge-Versuch den Blocker, jede Ableitung
rät.** `mergeable_state: blocked` bei grüner CI heisst: ein required Kontext
fehlt oder steht nicht auf grün. Welcher, sagt die Einstellung — und die sperrt
der Agent-Proxy mit HTTP 403, ein MCP-Werkzeug dafür gibt es nicht. Der Ausweg
ist nicht Indizienarbeit, sondern ein Merge-Versuch über die API:

```
PUT /repos/<owner>/<repo>/pulls/<n>/merge
405 Required status check "Codex hat diesen Head geprueft" is expected.
```

Der Name steht dort wörtlich so, wie er in der Branch Protection eingetragen
ist. Scheitert der Versuch, kostet er nichts.

Am 24./25.9.2026 über drei Repos vermessen, nachdem ein Gate-Workflow entfernt
worden war und seinen required Kontext ohne Berichterstatter zurückliess:

| Repo | eingetragener Kontext | Art |
|---|---|---|
| `register-mcp` | `Codex hat den PR angesehen` | Check-Run |
| `srgssr-mcp` | `review-abgeschlossen` | Check-Run |
| `fedlex-mcp` | `Codex hat diesen Head geprueft` | Check-Run |

**Warum Ableiten hier systematisch fehlgeht.** GitHub nimmt als Check-Run-Name
den **Job**-Namen, nicht den des Workflows. Zwei der drei Kontexte enthalten die
Zeichenfolge «codex-gate» nicht, obwohl sie aus `codex-gate.yml` stammen; wer in
den Einstellungen danach sucht, findet nichts und hält die Regel für abwesend.
Trug der Job kein `name:`, nimmt GitHub die Job-ID — daher `review-abgeschlossen`.

Zwei Fehlschlüsse sind dabei belegt, beide aus **einer** Beobachtung gezogen:

- Aus einem Commit-Status auf den required Kontext geschlossen. In `fedlex-mcp`
  stand der Status `codex-gate` auf dem Head auf `success` und blockierte
  nichts, während der fehlende Check-Run den Merge hielt. Am Kontroll-PR waren
  beide rot — dort ist nicht zu unterscheiden, welcher von beiden eingetragen
  ist. Genommen wurde der auffälligere.
- Aus einer Check-Run-Liste auf den required Kontext geschlossen. Die Liste
  zeigt, was **berichtet** wurde; eingetragen sein kann ein Name, der gerade
  gar nicht erscheint. Genau das ist der Fall, um den es geht.

**Ein Vorbehalt, der zur Methode gehört:** Die Absage nennt immer nur den
**ersten** fehlenden Kontext. Ist ein zweiter eingetragen, zeigt ihn erst der
nächste Versuch. Nach jeder Änderung an der Einstellung also erneut versuchen,
bis der Merge durchgeht oder ein neuer Name fällt.

Die Kosten der Ableitung sind gemessen: ein Arbeitstag, an dem der PR-Text den
falschen Namen trug und in den Einstellungen nach einer Zeichenfolge gesucht
wurde, die dort nicht steht.

### Wenn zwei Agenten dasselbe tun

Vor dem Anlegen eines Branches mit vorgegebenem Namen prüfen, ob es ihn schon
gibt:

```bash
git ls-remote --heads origin claude/<name> | wc -l
```

Steht dort `1`, arbeitet jemand anderes daran — mit Schreibrecht auf denselben
Ref.

Ein PR mit leerem Diff wird geschlossen, nicht gemergt. Der Test ist
`get_files` auf dem PR: kommt `[]` zurück, ändert er nichts. Ein grüner Check
sagt dazu nichts — die CI prüft den Head, nicht die Differenz zur Basis.

Am 21.8.2026 liefen zwei Sessions dieselbe Aufgabe über 45 Repos, auf den
Branches `claude/codex-review-audit-templates-9sn6mx` und
`claude/codex-review-audit-7ioh56`. Wo die eine zuerst nach `main` kam, wurde
`main` in den Branch der anderen gemergt und der add/add-Konflikt zugunsten
von `main` aufgelöst. Übrig blieben 14 PRs, die durch sämtliche Gates grün
liefen und nichts enthielten; sie wurden gemergt und hinterliessen leere
Merge-Commits. Mit den zwei Folge-PRs, die aus demselben Grund gegenstandslos
waren, waren 16 der 59 PRs jenes Tages reine Reibung.

Dieselbe Klasse wie der handgeschriebene Stub, der denselben Feldnamen annahm
wie der Code: Nichts ist rot, weil nichts geprüft wird, worauf es ankommt.

## Teil 2 — Dieses Repo

**ruff:** gepinnt auf `0.17.3`, nur im `dev`-Extra von `pyproject.toml`.
Eine `.pre-commit-config.yaml` existiert nicht — es gibt keinen zweiten Pin
und damit auch keine Abweichung. Lokal vor dem Push genügt
`uv pip install --system -e ".[dev]"`; ein separates ruff nachzuinstallieren
ist nicht mehr nötig.

Vorher stand der Pin in einer `uv pip install`-Zeile der CI, zusammen mit den
Test-Abhängigkeiten. Ein `dev`-Extra gab es nicht, weshalb der Install ein
`|| uv pip install -e .` als Fallback trug — der wich still auf eine
unvollständige Umgebung aus und liess den Fehler erst einen Schritt später
auftauchen, als «ruff not found» statt als «Extra fehlt». Beides ist weg.

Die Zahl hier wandert: Dependabot hebt den Pin an. Im Zweifel gilt
`pyproject.toml`, nicht diese Zeile.

Zweimal ist genau daran etwas gerissen. Nach `0.16.1 → 0.16.3` (PR #45) stand
die alte Zahl noch da; das Gate gab es damals noch nicht, und die Abweichung
blieb still. Nach dem Zug auf `0.16.4` gab es das Gate — und der Default-Branch
lag drei Tage rot (Läufe 127 und 128), weil niemand eine Prosazeile nachzog.
Ein vorhergesagter Fehler, den niemand behebt, ist kein Gate, sondern eine
Fussnote: Wer den roten Haken als bekannt abtut, hat sich angewöhnt, ihn zu
übersehen, und übersieht den nächsten mit.

Deshalb zieht der Nachzug jetzt von selbst: `python scripts/check_claude_md.py
--fix` schreibt die Zahl nach, und auf Dependabot-PRs tut das
`claude-md-nachziehen.yml` ungefragt. Was `--fix` kann und was bewusst nicht,
steht weiter unten bei «Diese Datei wird selbst geprüft».

Vor dem Lauf `ruff --version` prüfen: ein älteres ruff früher im `PATH`
schlägt den Pin, ohne dass der Install etwas meldet. `scripts/check_ruff_pin.py`
sagt es einem sonst erst in der CI — es prüft beide Aufrufwege (`ruff` aus dem
`PATH` und `python -m ruff`). Ein per `uv tool install` global abgelegtes ruff
unter `~/.local/bin` gewinnt gegen das Extra; dann entweder jenes entfernen oder
die Gates mit `python -m ruff` fahren.

**Gates, wörtlich aus `ci.yml`** (Matrix: Python 3.11 / 3.12 / 3.13):

```bash
python scripts/check_ruff_pin.py
ruff check src tests scripts
ruff format --check src tests scripts
PYTHONPATH=src pytest tests/ -m "not live" -v --cov=hn_tech_signal_mcp --cov-report=term-missing --cov-fail-under=65
python scripts/check_version_sync.py
python scripts/check_claude_md.py
```

Der `pytest`-Aufruf ist zugleich das Coverage-Gate: `--cov-fail-under=65`
steht im Befehl, nicht in einer Konfigurationsdatei. Ein Lauf über eine
einzelne Testdatei fällt daran, nicht am Test. Die ruff-Pfade stehen ohne
Schrägstrich (`src tests scripts`) — dasselbe Ergebnis, aber beim Kopieren
zwischen Repos nicht verwechseln.

**`ci.yml` ist von Hand startbar** (`workflow_dispatch`, seit 4.10.2026). Ohne
den Schlüssel laufen die Gates nur auf `push` nach `main` und auf einen PR; wer
sie auf `main` ohne Änderung erneut fahren will, braucht einen Vorwand-Commit.
Am 3.10.2026 kam genau diese Frage — ein roter Lauf sollte nach der Behebung
erneut laufen, die Behebung lag aber schon eine Woche in `main` und zu ändern
war nichts mehr. Ein Leer-Commit dafür steht für immer in der Historie, der
Dispatch kostet nichts. Dass der Schlüssel da ist, hält
`tests/test_ci_workflow.py` fest, und zwar als Schlüssel im `on:`-Block und
nicht als Zeichenfolge irgendwo in der Datei: Ein auskommentiertes
`# workflow_dispatch:` ist kein Knopf, würde einen Teilstring-Test aber
erfüllen.

**Dass er wirkt, ist gemessen und nicht aus der Dokumentation geschlossen.**
Der Dispatch lief, *bevor* der Schlüssel in `main` war: Lauf #179 vom
4.10.2026, `event: workflow_dispatch`, auf `claude/github-actions-error-dmovih`,
grün über alle drei Python-Versionen, während `main` ihn noch nicht trug. Die
geläufige Lesart «`workflow_dispatch` wirkt erst vom Standard-Branch aus»
trifft es also nicht: Registriert ist der Workflow über seinen Pfad, und
`.github/workflows/ci.yml` gab es auf `main` längst; gefahren wird dann die
Fassung des angefragten Refs. **Nicht gemessen** ist der andere Fall — eine
Workflow-Datei, die es auf `main` überhaupt noch nicht gibt. Wer von hier auf
den schliesst, hat es erfunden.

Zweierlei daran ist übertragbar. Ein `204` auf den Dispatch-Endpunkt ist kein
gestarteter Lauf, sondern eine angenommene Anfrage — der Beleg ist der Eintrag
in der Lauf-Liste, nicht der Statuscode. Und ein Dispatch auf einem
Feature-Branch kostet nichts und beantwortet die Frage in einer Minute; die
Alternative war, der Dokumentation zu glauben und den Absatz mit einer
Behauptung zu schreiben, die niemand geprüft hat.

**Das Versions-Sync-Gate gehört dazu.** `scripts/` enthält
`check_ruff_pin.py`, `check_version_sync.py`, `check_claude_md.py`,
`classify_live_run.py` und `record_fixtures.py`. Die Version ist `dynamic` und kommt aus
`src/hn_tech_signal_mcp/__init__.py` (`0.5.0`); `server.json` trägt sie zweimal
(`version` und `packages[0].version`), beide READMEs je einmal im Badge. Weil
`pyproject.toml` die Zahl gar nicht nennt, fiel beim Anheben früher leicht eine
der Stellen unter den Tisch — genau das hält jetzt `check_version_sync.py` fest,
statt auf Sorgfalt zu setzen. Es prüft zusätzlich, dass in `src/` keine
hartkodierte Version steht.

An dieser Stelle stand bis zu dieser Änderung das Gegenteil: «Drei ist die
ganze Liste — es gibt kein Versions-Sync-Gate», zusammen mit der Angabe,
`scripts/` enthalte nur `record_fixtures.py`. Das war überholt, seit das Skript
und sein CI-Schritt dazukamen. Eine Konventionsdatei, die eine Prüfung
*bestreitet*, die es gibt, ist schlimmer als eine, die sie verschweigt: Wer eine
Version anhebt, verlässt sich auf den Absatz und sucht das rote Gate zuerst an
der falschen Stelle.

`scripts` steht seit dem Fixture-Recorder mit im Gate. Vorher lag dort nichts;
ein ungeprüftes Verzeichnis fällt erst auf, wenn etwas drin steht.

**`classify_live_run.py` entscheidet, ob `live-sources.yml` ein Issue anfasst.**
`if: failure()` und `if: success()` kennen zusammen zwei Antworten; ein
Live-Lauf hat drei. Die dritte ist `unknown`: Die Suite ist nicht gelaufen — ein
gescheitertes `uv pip install`, ein Timeout, eine umbenannte Marke — und über
die Quellen sagt der Lauf dann nichts.

Der teurere Fehler war die andere Richtung. Überspringt die Suite jeden Test,
endet pytest mit `0`; das traf `success()`, und der Aufräumschritt schloss ein
offenes Drift-Issue mit dem Satz «Die Quellen antworten wieder wie erwartet»,
ohne dass eine einzige Quelle gefragt worden wäre. Ein Melder, der auf einen
Nicht-Lauf hin entwarnt, ist schlimmer als keiner.

Deshalb liest die Einordnung das JUnit-XML statt des Exit-Codes: Der Exit-Code
sagt `0` für «alles grün» und für «alles übersprungen» dasselbe, das XML zählt
Tests, Übersprungene, Fehlschläge und Fehler getrennt. `finding` öffnet oder
kommentiert, `clear` schliesst, `unknown` lässt den Thread in Ruhe. Den Text
für das Issue schreibt die Einordnung selbst (`--issue-body`): die gefallenen
Tests mit der ersten Zeile ihrer Meldung, keine Vermutung über die Ursache.
`test_der_workflow_liest_den_text_aus_der_einordnung` hält fest, dass der
Workflow ihn auch postet.

**Rot wird der Job nicht mehr bei jedem `unknown`** (seit 27.9.2026): `finding`
ist sofort rot, `unknown` erst beim **dritten Lauf in Folge**
(`UNKNOWN_RUNS_UNTIL_RED`). Grund ist gemessen, nicht vermutet: arXiv drosselt
nach IP, GitHub-Runner teilen ihre IPs mit aller Welt, und der Zeitplan lief vom
13. bis 15.9.2026 täglich rot, ohne dass an den Quellen etwas war. Ein Haken,
der jeden Tag rot steht, wird zur Tapete — und mit ihm der nächste, der etwas
bedeutet; dieselbe Erosion, die weiter oben schon drei rote Tage auf `main`
gekostet hat.

Gezählt werden **Läufe**, nicht Kalendertage. Beim täglichen Zeitplan ist das
dasselbe, ein zusätzliches `workflow_dispatch` zählt aber mit. `clear` **und**
`finding` setzen die Serie zurück — auch `finding`, denn ein Lauf mit Befund hat
die Quellen ja erreicht.

**Grün ist dabei keine Entwarnung.** Der Zustand bleibt `unknown`, und der
Schritt, der das Drift-Issue schliesst, hängt unverändert an `clear`. Ginge ein
mildes `unknown` dort als `clear` durch, machte der Melder ein offenes Issue zu,
ohne dass eine Quelle geantwortet hätte — der teuerste Fehler, den dieses Skript
verhindern soll. `test_gruen_ist_keine_entwarnung` hält das fest.

Die Serie überlebt einen Lauf im **Actions-Cache** (`live-state.json`), nicht in
einem Commit oder Issue: Er braucht keine zusätzliche Berechtigung und ist je
Branch getrennt, sodass ein Dispatch auf einem Feature-Branch den Zähler des
Default-Branch nicht verdirbt. Geht der Cache verloren, beginnt die Serie bei 0
— der Job wird dann **später** rot, nie früher, und die Einordnung sagt es im
Log. Ein stiller Verlust wäre schlimmer als ein später Haken.

Die Verdrahtung ist selbst geprüft: `test_der_workflow_haengt_an_red_nicht_an_state`
liest `live-sources.yml` und fällt, wenn der Schluss wieder an `state != 'clear'`
hängt oder die Cache-Schritte fehlen. Ein Skript, das `red` ausgibt, und ein
Workflow, der es nicht liest, wären zusammen wirkungslos. Sie steht in `scripts/` und nicht in einem `run:`-Block, weil der
einzige Teil des Workflows, der etwas behauptet, sonst an der einzigen Stelle
läge, an der ihn niemand testen kann — `tests/test_classify_live_run.py`.

**Diese Datei wird selbst geprüft.** `scripts/check_claude_md.py` hält vier
Angaben aus Teil 2 gegen ihre Quellen: den Gate-Block gegen die `run:`-Schritte
aus `ci.yml`, den zitierten ruff-Pin gegen `pyproject.toml`, die erwähnten
Skripte gegen `scripts/` (in beide Richtungen — ein unerwähntes Skript fällt
genauso auf wie ein genanntes ohne Datei) und die Zahl der Live-Tests gegen die
Testdateien. Jede dieser Angaben muss vorhanden sein: Wer sie herausnimmt,
statt sie zu korrigieren, fällt ebenfalls, sonst wäre Löschen der bequemste Weg
am Gate vorbei.

Bewusst ungeprüft bleibt, was sich nur als Prosa fassen lässt — die Zahl der
aufgezeichneten Antworten, die Beschreibung von `live-sources.yml`, jede
Begründung. Ein Gate mit Fehlalarmen wird abgeschaltet und schützt danach gar
nichts; lieber vier belegte Angaben als zwölf wacklige.

**`--fix` zieht nach, statt nur zu melden.** Drei der vier Angaben lassen sich
aus ihren Quellen ableiten — Gate-Block, ruff-Pin, Live-Zahlen —, und genau die
hat bisher Handarbeit nachgetragen. Zwei Grenzen sind Absicht:

- Die **Skript-Liste** hat keine Reparatur. Ein unerwähntes Skript braucht
  einen Satz darüber, was es tut; den kann niemand aus dem Dateinamen ableiten,
  und eine erfundene Zeile wäre schlimmer als die rote Runde — sie machte das
  Gate grün über einer Angabe, die nie jemand geprüft hat.
- `--fix` korrigiert eine **falsche** Angabe, es stellt keine **entfernte**
  wieder her. Sonst wäre Löschen erneut der bequemste Weg am Gate vorbei,
  diesmal einer, den die Automatik selbst zuschüttet.

Repariert wird nie blind: Nach jeder Reparatur läuft dieselbe Prüfung noch
einmal über den neuen Text; greift sie nicht, endet der Lauf mit einem
`ReparaturError` statt mit einem grünen Haken über halber Arbeit. Und `ci.yml`
ruft den Check weiter **ohne** `--fix` auf — ein Gate, das sich selbst
repariert, kann nie rot werden. Beide Seiten dieser Trennung hält
`tests/test_check_claude_md.py` fest.

**`claude-md-nachziehen.yml` fährt `--fix` auf Dependabot-PRs** und committet
das Ergebnis auf den PR-Branch. Nur dort: Bei einem PR von Hand sitzt der Autor
davor und sieht das rote Gate, ein Bot-PR hat niemanden. Der Commit stammt vom
`GITHUB_TOKEN`, und daraus erzeugt GitHub keinen gewöhnlichen Folgelauf — der
PR-Haken bleibt am vorigen Commit stehen oder der neue Lauf wartet auf Freigabe.
Das ist ein Klick; die drei roten Tage auf `main` waren der Grund, und die
verhindert der Nachzug so oder so. Ein Kommentar am PR sagt es, damit niemand
den roten Haken für einen gescheiterten Nachzug hält.

**Live-Tests (DRIFT-005, behoben):** `live-sources.yml` fährt die
`@pytest.mark.live`-Tests gegen HackerNews, arXiv, Lobste.rs und GitHub —
täglich nach `cron: "17 5 * * *"`, dazu `workflow_dispatch`. Ein roter Lauf eröffnet ein Issue
mit Label `live-drift` oder kommentiert das offene, ein grüner schliesst es
wieder; ohne das sieht ein roter Zeitplan niemand, und ein Melder, der nie
entwarnt, wird ignoriert. Beides nur auf dem Default-Branch: ein grüner
Dispatch auf einem Feature-Branch sagt nichts über `main`.
`ci.yml` wählt Live-Tests weiterhin per `-m "not live"` ab und meldet sie als
«12 deselected»: 12 Fälle aus 10 Funktionen, denn `test_live_hn_extended_feeds`
ist dreifach parametrisiert (`ask`, `show`, `job`). Wer die Funktionen zählt und
die Differenz für einen Fehler hält, sucht umsonst — hier stand vorher «11», was
auf keine der beiden Zählweisen passt. Alle drei Zahlen dieses Satzes prüft
`scripts/check_claude_md.py` — «12 deselected» gehört dazu, weil ein Nachzug an
nur einer Hälfte den Satz still in sich widersprüchlich machte.
Der Workflow installiert bewusst kein ruff — der Pin bleibt einmalig.

**Der Cron-Ausdruck ist keine Startzeit.** `17 5 * * *` steht seit dem
14.8.2026 unverändert in der Datei — einmal gesetzt, nie geändert, nachgeprüft
mit `git log --follow -p` auf die Zeile. Eingehalten hat GitHub ihn in keinem
einzigen der 50 geplanten Läufe (#5–#54, 15.8.–3.10.2026), und der Verzug ist
nicht konstant:

| Zeitraum | Läufe | Start (UTC) | Verzug |
|---|---|---|---|
| 15.8.–26.8. | 12 | 05:42–05:53 | 25–37 min |
| 27.8.–28.8. | 2 | 16:32–17:27 | 11 h 15–12 h 10 |
| 29.8.–3.10. | 36 | 09:06–11:42 | 3 h 50–6 h 25 |

Bis zum 3.10. waren daran zwei Dinge brauchbar: Kein Lauf hatte vor 05:42 UTC
begonnen, und seit dem 29.8. lag das Band sechsunddreissig Läufe lang zwischen
09:06 und 11:42. Wer einen Lauf im Fenster um 05:17 suchte, fand keinen und
hielt den Zeitplan für ausgefallen.

**Warum sich das Band verschoben hat, ist nicht gemessen.** An der Datei lag es
nicht, der Ausdruck ist derselbe; GitHub führt `schedule` als Best-Effort und
verzögert bei Last — mehr als diese Zuordnung gibt die Messung nicht her. Wer
aus dem dritten Regime ein Fenster für morgen macht, hat es erfunden: Die zwei
Läufe vom 27./28.8. liefen elf und zwölf Stunden zu spät, unter demselben
Ausdruck. Ob der Zeitplan noch läuft, beantwortet deshalb nur, **ob** für einen
Tag ein Lauf existiert — nicht, wann er lief.

**Beinahe falsch aufgeschrieben.** Der erste Entwurf dieses Absatzes nannte
«09:53 bis 11:42 UTC» als *die* Startzeit. Die Spanne stammte aus den letzten
zwölf Läufen, die alle im dritten Regime liegen — für dieses Fenster richtig,
als Aussage über den Zeitplan erfunden. Aufgefallen ist es erst, weil die
Abfrage auf alle 50 Läufe erweitert wurde, statt die zwölf für den Bestand zu
nehmen; dieselbe Klasse wie die drei gesperrten Zeitpunkte weiter oben, aus
denen keine Dauer wird.

**Nachtrag 7.12.2026: «nie zu früh» ist widerlegt, und das Prüfkriterium
auch.** Hier stand bis dahin, der Zeitplan feuere nie zu früh, nur zu spät.
Von 113 geplanten Läufen bis zum 6.12. begann genau einer vor 05:17: #114 am
3.12. um 05:04. Der 2.12. ist der einzige Tag ganz ohne Lauf; #113 begann am
1.12. um 23:54. Entweder gehört #113 zum Termin vom 2.12. und kam rund fünf
Stunden zu früh, oder #114 ist der um einen Tag verspätete Lauf vom 2.12.
GitHub verrät nicht, zu welchem Termin ein Lauf gehört; welche Lesart stimmt,
ist nicht zu entscheiden.

Damit fällt auch der Satz darüber: Ob der Zeitplan läuft, beantworte, ob für
einen Tag ein Lauf existiert. Für den 2.12. existiert keiner, und der Zeitplan
lief trotzdem. Tragfähig bleibt nur der Abstand zwischen zwei Läufen über
mehrere Tage, nicht der einzelne Kalendertag.

Der widerlegte Satz stammte aus 50 Läufen und war als Gesetz formuliert —
unmittelbar über dem Absatz, der genau davor warnt. Eine Regel, die eine Datei
über sich selbst notiert, wirkt nicht von allein auf den nächsten Absatz.

**Fixtures: aufgezeichnet.** `tests/fixtures/` hält 71 echte Antworten;
Herkunft, Schlüssel, Auswahlregel und SHA-256 stehen je Datei in
`tests/fixtures/PROVENANCE.md` — Portfolio-Konvention, gleich wie in
`swisstopo-mcp` und `swiss-environment-mcp`. Neu aufzeichnen mit
`PYTHONPATH=src python scripts/record_fixtures.py`, geladen wird über
`tests/fixture_data.py`. Die respx-Stubs in `tests/test_server.py` bleiben für
die Fehlerpfade — Timeout, 5xx, leere Trefferliste —, die sich nicht auf Zuruf
aufzeichnen lassen.

Die Zahl wandert, wenn sich die *Form* einer Anfrage ändert, nicht nur ihr
Inhalt: Der Umbau von `arxiv_latest` auf eine OR-Abfrage (27.9.2026) liess
`arxiv_latest_2.xml` gegenstandslos werden, weil es die zweite Einzelabfrage
gar nicht mehr gibt; der Recorder hat es als veraltet entfernt. Sie wandert
aber auch mit dem Tag: Am 3.11.2026 sprang sie von 44 auf 71 — vier davon sind
die neu erreichbare GitHub-Suche (Trending und die drei Topics des Digests),
dreiundzwanzig gehören `hn_discussion`. Der Recorder nimmt die Diskussion zur
jeweils obersten HN-Story, und die trug an dem Tag 16 direkte Kommentare statt
einer Handvoll. Diese Zahl prüft kein Gate — wer sie von Hand nachzieht, prüfe
sie mit `ls tests/fixtures/*.json tests/fixtures/*.xml | wc -l`.

Eine Aufzeichnung je **Abfrage**, nicht je Endpunkt: `hn_top_stories` holt erst
eine ID-Liste und dann jede Story einzeln, `hn_discussion` steigt den
Kommentarbaum hinab, `tech_signal_digest` fächert mit `asyncio.gather` über alle
Quellen zugleich auf. Zugeordnet wird deshalb nach der Anfrage und nie nach der
Reihenfolge.

Zwei Stolperstellen, die beim Aufzeichnen auffielen:

- `hn_search` schreibt `int(time.time()) - days_back * 86400` in die URL. Der
  Schlüssel einer Aufzeichnung ändert sich damit **jede Sekunde**; die Tests
  halten die Uhr auf dem Aufnahmezeitpunkt an und rechnen ihn aus dem
  Schlüssel zurück, statt eine Zahl einzutragen.
- Der Recorder fasst gleiche Anfragen zusammen. Die Story der Diskussion lag
  schon unter ihrem `hn_top`-Namen im Ordner — `hn_discussion_1.json` ist
  bereits ein Kommentar. Wer die Story sucht, sucht nach `type == "story"` mit
  aufgezeichneten `kids`, nicht nach dem Dateinamen.

**Befund bis Oktober 2026 — eine Quelle fehlte:** `api.github.com/search/repositories`
antwortete aus der Aufnahmeumgebung mit HTTP 403 (`sessions are bound to their configured
repositories`). Gemessen, nicht aus der Meldung geschlossen: dieselbe 403 kommt
mit und ohne Token, ohne `Server`-Header, ohne `x-github-request-id` und mit
`documentation_url` auf docs.anthropic.com — die Anfrage erreicht GitHub nie.
Gesperrt ist der **Pfad**, nicht der Host und nicht die Authentisierung; ein
eigenes `GITHUB_TOKEN` ändert daran nichts, nötig ist eine Umgebung ohne diese
Beschränkung. `github_trending_ai` blieb deshalb bei handgeschriebenen Stubs;
die Begründung stand als `NICHT_VON_HIER` im Recorder und steht dort seit dem
3.11.2026 als Kommentar — der Eintrag selbst ist leer, siehe unten.

Der Aufruf steht trotzdem im `PLAN` — er war einmal herausgenommen, und damit
war die Lücke zwar dokumentiert, aber selbst mit Zugriff nicht mehr zu
schliessen: der Lauf hätte sie gar nicht angefahren. Eine dokumentierte Lücke
ohne den Weg, sie zu füllen, ist keine Lücke mehr, sondern ein Loch mit
Beschriftung. Ein von der Umgebung abgewiesener Pfad (`GESPERRT`) wird beim
Aufzeichnen mit Begründung übersprungen statt wiederholt — das Werkzeug meldet
ihn als gewöhnlichen Fehler, und der sah für den Recorder aus wie ein
Retry-Grund: vier Versuche, 14 Sekunden Backoff, danach ein `raise`, der den
ganzen restlichen Plan mitnahm. Eng gefasst: eine 403 **ohne** diese Signatur
läuft weiter durch den Backoff, sonst wäre eine einmal schliessende Quelle
dauerhaft ohne Aufzeichnung.

**3.11.2026: die Lücke ist geschlossen.** Dieselbe Signatur, die die Sperre
belegt hatte, belegte das Gegenteil: `search/repositories` antwortete mit 200,
`Server: github.com`, einer `X-Github-Request-Id` und
`X-Ratelimit-Resource: search`. Der erste vollständige Lauf scheiterte noch an
arXiv (dreimal 429, dann Timeouts); der zweite um 08:32 UTC lief durch und
zeichnete die Trending-Suche und die drei Topics des Digests ohne Zutun mit
auf — genau dafür stand der Aufruf die ganze Zeit im Plan. Eine reine
GitHub-Aufzeichnung dazwischen wäre falsch gewesen: Das Aufräumen am Ende
entfernt alles, was der Lauf nicht erzeugt, also die übrigen Belege.

Die Aufzeichnung belegt nebenbei, was PR #85 nur aus der Spec hatte: Jede
Antwort trägt `incomplete_results` als Wahrheitswert auf oberster Ebene.
`test_die_aufgezeichnete_suche_traegt_incomplete_results` hält das fest —
benennt GitHub das Feld um, fällt es beim nächsten Aufzeichnen auf, und nicht
erst an einem zweiten leeren 29.10.

Nachgezogen ist, was an der Lücke hing: `NICHT_VON_HIER` ist leer (die
Begründung steht als Kommentar daneben), `github` fährt in `WERKZEUGE` mit, und
an die Stelle des Tests, der die Lücke begründet verlangte, tritt
`test_die_github_suche_ist_aufgezeichnet`. Die Ausnahme im Abspielen, die jede
GitHub-Anfrage ohne Aufzeichnung still mit der 403 beantwortete, ist weg — sie
hätte jetzt eine Anfrage verdeckt, deren Form nicht mehr zur Aufzeichnung
passt. `GESPERRT` und seine Tests bleiben: Kehrt die Sperre zurück, überspringt
der Lauf den Aufruf wieder, das Aufräumen entfernt die GitHub-Belege, und
`test_jeder_aufruf_ohne_aufzeichnung_ist_als_gesperrt_begruendet` verlangt den
Eintrag in `NICHT_VON_HIER` zurück.

**Die Vorhersage war zur Hälfte falsch.** Vor dem Lauf stand hier, mit einer
simulierten `github_1.json` gemessen, welche zwei Tests fallen würden. Einer
fiel wie angekündigt. Der andere — `test_keine_aufzeichnung_liegt_unbenutzt_herum`
— fiel nicht: Er prüft gegen `PROVENANCE.md`, nicht gegen die Replay-Tests,
und gefallen war er in der Simulation nur, weil der Platzhalter dort fehlte.
Stattdessen fiel ein Test, den niemand vorhergesagt hatte:
`test_der_digest_haelt_den_ausfall_einer_quelle_aus` bekam seinen Ausfall bis
dahin von der Lücke selbst geschenkt. Sein Zweck bleibt, die Voraussetzung ist
weg; er verlangt den Ausfall jetzt ausdrücklich (`quelle_ohne_github`). Eine
Simulation misst, was sie nachbildet — der Platzhalter bildete weder den
Nachweis noch die Digest-Aufzeichnungen nach.

Zwei Zusicherungen hingen an derselben Lücke und waren deshalb zu schwach:
Vom Digest verlangte die Suite nur «mindestens drei gefüllte Quellen», jetzt
alle vier. Und der neue Aufzeichnungs-Test verglich in seiner ersten Fassung
nur den Suchausdruck — der Digest fragt `topic:llm stars:>=100` wörtlich gleich,
nur nach `updated` sortiert, und so blieb der Test grün, als die
Trending-Aufzeichnung fehlte. Die Gegenprobe hat es gezeigt; geprüft werden
jetzt Ausdruck und Sortierung.

Alles Weitere (Tool-Übersicht, Setup, Beispiele) steht in `README.md`,
`EXAMPLES.md` und `audits/`.
