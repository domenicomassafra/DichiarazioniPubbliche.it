# DP-638 — fondazione della macchina giornaliera

La macchina giornaliera collega discovery, cattura durevole, estrazione delle
dichiarazioni, verifica fattuale, revisione editoriale autenticata e proiezione
pubblica. Il servizio `public-release` esegue il flusso prima dell'export. Una
cattura o un verdetto persistito non bastano da soli: diritti, integrità,
verifica, privacy e review restano gate separati.

## Configurazione delle fonti

Il solo registro delle fonti è config/daily-sources.v1.json. Ogni voce ha:

- id: identificatore stabile e univoco;
- name e publisher: nome della fonte e soggetto editore;
- kind: public_rss oppure youtube_channel;
- discovery_url: URL HTTPS effettivo del feed;
- channel_id: obbligatorio per i canali YouTube;
- max_items_per_run: limite per singola fonte.

I limiti globali sono versionati nello stesso file. La configurazione abilita
la discovery e non concede diritti di acquisizione, trattamento o pubblicazione.
La rilevanza del singolo contenuto continua a passare dal contratto
ingestion_relevance; i controlli privacy e diritti restano separati. I modelli
e le consegne esterne non sono configurati in questo registro.

## Persistenza privata

La migrazione `20261112-add-dp638-daily-machine.sql` crea quattro tabelle
additive. La migrazione `20261204-converge-dp638-daily-machine.sql` converte lo
schema storico del MiniPC. La migrazione `20261209-dp638-single-model-verdict.sql`
allinea il contratto dei verdetti alla decisione owner del 4 dicembre:

| Tabella | Dati |
|---|---|
| daily_capture | riferimento a content_capture, URL, tipo, data, hash del contenuto e del testo normalizzato |
| daily_statement | citazione esatta, offset, fonte, persona candidata, momento, tema e stato |
| daily_verdict | verdetto fattuale, spiegazione, evidenze, primo passaggio e controllo |
| daily_run | stato e contatori della corsa giornaliera |

La migrazione è ripetibile e non modifica righe preesistenti. Non contiene
aggiornamenti temporali ai job storici. Il censimento DP-304 registra queste
tabelle come set di migrazione versionato; lo schema canonico v1 resta intatto.
La cattura punta a un record già presente in content_capture; il corpo resta
nel CaptureBodyStore esistente. Lo store richiede un SourceFamilyUseGuard
che autorizzi EXTRACT_CANDIDATES, o PARSE_TEXT per RSS e YouTube. La cattura
deve essere CLEARED, senza sospensioni, con retention DURABLE_PRIVATE o
DURABLE_PROVENANCE e un corpo ancora disponibile. La cattura lega
contenuto, fonte e URL; la dichiarazione lega inoltre cattura, hash e URL con
una chiave esterna composta e verifica la citazione all'offset esatto.
Le righe daily_capture sono immutabili. Il chiamante deve leggere il corpo
tramite CaptureBodyStore, dopo il controllo dei diritti, e produrre
captured_text con il parser previsto. DailyStore verifica hash, lunghezza e
citazione rispetto a quel testo normalizzato; non esegue il parsing e non
attesta autonomamente che il testo derivi dal corpo.

Tutte le tabelle restano private. daily_statement.status ammette solo
CANDIDATE e stati HELD_*; non esiste uno stato PUBLISHED. Un candidato
persistito non è una review e non è una pubblicazione.

## Contratto dei verdetti

Le dichiarazioni fattuali possono avere uno dei seguenti valori:

| Valore persistito | Etichetta |
|---|---|
| TRUE | Vera |
| MOSTLY_TRUE | In gran parte vera |
| MISLEADING | Fuorviante |
| FALSE | Falsa |
| NOT_VERIFIABLE | Non verificabile |
| CONTRADICTORY_WITH_ITSELF | In contraddizione con sé stesso |

`claim_nature` è obbligatorio e non ha un valore predefinito. Le opinioni sono
registrate con `claim_nature = OPINION` e non possono avere una riga in
`daily_verdict`. Un fatto ordinario richiede un solo verdetto del modello
autorizzato `opencode-go/deepseek-v4.1-flash`, seguito dalla review autenticata
`dp-auto`. La riga usa `agreement = SINGLE_MODEL`, `model_calls = 1` e
`check_pass = NULL`; la ricevuta del provider deve dimostrare la chiamata sul
gateway CLIProxyAPI locale. I vecchi valori `AGREE` e `DISAGREE` restano validi
per i record storici a due passaggi. `NOT_VERIFIABLE` e
`CONTRADICTORY_WITH_ITSELF` vengono persistiti ma passano a `HELD_NO_VERDICT`:
non sono pubblicabili e richiedono il processo aggiuntivo `2+1`. Nessun caso
incerto viene promosso automaticamente.

## Contratti di lettura

DailyStore espone letture esplicite:

- read_capture_metadata restituisce i metadati della cattura e la sua impronta;
- captured_content_ids_today restituisce i contenuti già catturati nella data
  Europe/Rome;
- il corpo si legge tramite il CaptureBodyStore esistente, dopo il controllo
  dei diritti; DailyStore non espone una seconda lettura del corpo;
- read_statement e read_statements restituiscono campi dichiarati e, se
  presente, il verdetto associato;
- save_statement accetta una citazione solo se coincide con il testo catturato
  all'offset dichiarato e se cattura, contenuto e fonte coincidono;
- set_statement_status può portare un candidato in uno stato HELD senza
  riscrivere la citazione o riaprire uno stato terminale;
- HELD_SOURCE_UNAVAILABLE esclude la dichiarazione dai candidati senza
  cambiare citazione, offset o cattura originale. Dopo la migrazione
  20261207-add-daily-statement-source-hold.sql, usare
  hold_statement_for_source_change con cattura e testo dal normale load_capture:
  richiede una cattura successiva della stessa fonte, con lo stesso parser
  del testo visibile e la citazione assente. Un estratto non basta.
  Oppure usare hold_statement_for_source_loss con l'ID dell'evento BODY_LOST
  della cattura originale già in quarantena. Senza prova o fuori da CANDIDATE
  non cambia alcuna riga; una ripetizione non modifica il motivo registrato.
  Rileggere read_statement per confermare stato e riferimento (nuova cattura
  o evento). Per una nuova dichiarazione si riparte da una cattura valida;
- read_verdict restituisce evidenze, il verdetto del modello, la ricevuta e
  l'eventuale secondo passaggio storico;
- read_run restituisce stato, contatori e rapporto della corsa;
- statement_count restituisce un conteggio per data.

Le letture di dichiarazioni e metadati non includono il corpo della cattura.
DailyStore scrive solo le quattro tabelle DP-638; source, content_item,
content_capture e provider_receipt restano posseduti dai rispettivi store.
Nessun metodo dello store genera o scrive la proiezione pubblica.

## Prova locale della migrazione

Applicare le migrazioni soltanto a un database PostgreSQL usa-e-getta che
contenga le tabelle esistenti source, content_item e content_capture definite
nello schema di base. Preparare una cattura già autorizzata con diritti
CLEARED, hold NONE e retention durevole, usando una fonte diversa da public_rss.

Poi applicarle in ordine con `psql -v ON_ERROR_STOP=1 -f`. Inserire un record di
prova collegato a `content_capture`, salvare un verdetto `SINGLE_MODEL` con
`check_pass` nullo e verificare il readback. Non usare il database live per
passare i test. Sul MiniPC, la migrazione di produzione richiede prima un
backup completo verificato e il confronto dello schema corrente.

La migrazione `20261209` modifica soltanto i vincoli di `daily_verdict`:
`check_pass` diventa nullable, `model_calls` ammette 1 e il vincolo sulla forma
impone coerenza tra `SINGLE_MODEL` e i vecchi record a due passaggi. Non cambia
righe esistenti. `IF NOT EXISTS` non corregge tabelle già presenti con colonne o
vincoli diversi: leggere lo schema live prima di applicarla.

Il backup e il restore drill includono tutte e quattro le nuove tabelle. Il
timer giornaliero, l'invio di riepiloghi e la pubblicazione restano fuori da
questa fondazione.

## Rilascio web giornaliero

Il servizio `dichiarazioni-pubbliche-public-release.service` esporta sul MiniPC
i dossier che superano la rivalidazione di produzione. La proiezione si
ricostruisce da PostgreSQL a ogni corsa. Una revoca può quindi togliere un
dossier anche quando non arrivano nuove dichiarazioni. Lo stato storico
`daily_statement.PUBLISHED` non concede accesso alla proiezione.

Se cambiano i dati pubblici o il commit installato, il servizio invia il solo
indice già validato al Mac Studio per la build Astro con Node 24. Recupera i
file compilati, usa DP481 per preparare la release sul MiniPC, ripete il
controllo sui dati, poi attiva con confronto sul puntatore corrente e verifica
HTTP. Il ripristino della vecchia release è ammesso solo se tutti i suoi
dossier sono ancora identici a quelli autorizzati nella nuova. Il Mac Studio
serve per la compilazione quando il contenuto o il commit cambiano.

Il timer nativo gira alle 12:00 Europe/Rome. Dopo la promozione del codice
approvato nel mirror e l'installazione delle unità versionate, eseguire
`systemctl --user enable --now dichiarazioni-pubbliche-public-release.timer`.
L'abilitazione del timer non richiede un avvio manuale: la prima corsa è quella
naturale delle 12:00 Europe/Rome. Avviare il servizio fuori orario soltanto
quando una issue o un'istruzione dell'owner autorizza esplicitamente quella
corsa.

Per la prima build di un nuovo commit passare `DP638_RELEASE_GIT_SHA` al
gestore systemd una volta. Il commit deve già essere in `origin/main` sul Mac
Studio. Dopo che la corsa termina e DP481 `verify` conferma la release con quel
commit, rimuovere il pin con
`systemctl --user unset-environment DP638_RELEASE_GIT_SHA`. Le corse successive
leggono il commit dalla release attiva. I template Healthchecks registrano
l'esito del servizio.
Il servizio usa l'alias `macstudio` in `~/.ssh/config`: con `PrivateTmp`
attivo, OpenSSH rifiuta gli include di sistema appartenenti a root.

## Fonte aperta e citazioni dalla stampa

Per un resoconto non RSS, il Senato pubblica i documenti Akoma Ntoso su
[GitHub con licenza CC BY 4.0](https://github.com/SenatoDellaRepubblica/AkomaNtosoBulkData).
Il produttore DP-468 lega testo, estratto e persona a una versione immutabile.
La decisione del 24/10 copre la sola discovery privata. Per la prima uscita
servono l'attestazione di riuso dell'esatto estratto e i controlli correnti
di privacy, attribuzione, revisione editoriale e contestazioni.

La decisione del 4 dicembre 2026 ammette fonti RSS e YouTube e citazioni
testuali con link, autore, data e fonte, accompagnate dalla nostra spiegazione.
Non attribuisce al feed o al canale una licenza generale. L'[articolo 66](https://www.gazzettaufficiale.it/atto/serie_generale/caricaArticolo?art.codiceRedazionale=041U0633&art.dataPubblicazioneGazzetta=1941-07-16&art.flagTipoArticolo=0&art.idArticolo=66&art.idGruppo=13&art.idSottoArticolo=1&art.idSottoArticolo1=10&art.progressivo=0&art.versione=1)
della legge 633/1941 riguarda i discorsi pubblici d'interesse politico o
amministrativo e richiede anche il luogo del discorso. L'[articolo 70](https://www.normattiva.it/uri-res/N2Ls?urn:nir:stato:legge:1941-04-22;633~art70)
ammette citazioni per critica o discussione, nei limiti dello scopo e senza
concorrenza allo sfruttamento economico dell'opera; indica titolo, autore,
editore ed eventuale traduttore se figurano nell'opera. Niente contenuti integrali.
La rivalidazione continua a richiedere identità, parole esatte, privacy,
controllo editoriale autenticato e assenza di contestazioni attive.

### Primo percorso editoriale automatico

Il percorso `dp-auto` verifica per ora un solo profilo a basso rischio, l'intervento
scritto della senatrice Cristina Tajani nella seduta 310. Non approva in blocco i
vecchi candidati `HELD`, non assume che una trascrizione incerta sia corretta e
non firma ricevute di un modello. Controlla l'XML del Senato, la licenza del commit,
la scheda ufficiale della persona, il giorno, l'hash e gli offset esatti. Il breve
estratto non sostituisce il resoconto; lo si distingue dal titolo parafrasato e
si pubblicano solo l'identità nella funzione pubblica e il passaggio rilevante.
L'etichetta è Opinione, con una motivazione che non riscrive il giudizio come fatto.

L'art. 85 GDPR si applica insieme agli artt. 136–139 del Codice privacy e alle
[regole del Garante sull'essenzialità](https://www.garanteprivacy.it/home/docweb/-/docweb-display/docweb/9067692):
non è un'esenzione generale. `dp-auto` applica la policy privacy ai campi esatti
pubblicati, registra le sue decisioni e la revisione firmata nei registri già
esistenti. A ogni export rilegge fonte, diritti, privacy, contestazioni e ricevuta.
Una variazione o un'assenza di prove tiene fuori la dichiarazione. I permessi
del primo profilo scadono dopo 30 giorni e il timer non li rinnova in silenzio:
si rinnovano solo rilanciando a mano il comando di preparazione qui sotto, che
rinnova una licenza scaduta e ripete la decisione privacy sulla nuova versione.
Se cambia `PRIVACY_POLICY_VERSION`, entrambi gli editor accodano durante l'export
una nuova decisione collegata alla precedente; la policy aggiornata continua a
decidere se il campo può essere pubblicato.
Una licenza revocata o contestata non si rinnova; una contestazione aperta, anche
su una versione precedente, blocca comunque l'export. La revisione firmata della
nuova versione si accoda alla precedente.

Sul MiniPC, dopo l'installazione e un backup verificato, preparare il profilo con
`PYTHONPATH=poc python3 -m dichiarazioni_pubbliche.daily_auto_editor --database-url dichiarazioni_pubbliche --reviewer-authority-root "$HOME/.local/share/dichiarazioni-pubbliche/reviewer-authority"`.
La preparazione iscrive la credenziale locale con l'autorità nativa e il candidato
in `daily_statement` senza modificare i candidati storici. L'export trasforma il
candidato validato in dossier v2 per i lettori già attivi. Non indebolisce il gate
`AUTONOMOUS_V3_REVIEW_REQUIRED` dei vecchi dossier né attiva il consumer HTTP v3.

Sul database storico del MiniPC, applicare `20261204-converge-dp638-daily-machine.sql`
con `psql -v ON_ERROR_STOP=1 --single-transaction -f` dopo un backup completo
verificato. La migrazione conserva tutte e quattro le tabelle precedenti in
`dp638_legacy` e crea le nuove in `public`. I vecchi stati PUBLISHED restano
privati nell'archivio. I nuovi candidati ripartono dalla cattura comprovata.

### Revisione automatica di ogni candidato

`daily_source_editor` estende `dp-auto` dai soli profili fissati a ogni riga di
`daily_statement` con stato `CANDIDATE`. Per ciascuna riga rilegge il corpo
durevole con lo stesso parser, ricalcola l'hash del testo, verifica le parole
esatte all'offset, pretende una persona con nome, un link HTTPS pubblico, la
data completa e un record diritti corrente che permetta `EXTRACT_CANDIDATES`
sull'esatto hash e tipo del corpo. Poi applica la privacy sui campi pubblicati,
il controllo del rischio alto e la sospensione da contestazione, e firma un
evento di revisione con la credenziale locale `dp-auto`.

Le opinioni mantengono l'etichetta Opinione e una motivazione che le descrive
come giudizi, non come fatti controllabili. Una dichiarazione `FACTUAL` viene
considerata soltanto se esistono il verdetto del modello autorizzato, la
ricevuta provider riuscita, le evidenze ufficiali e il record `SINGLE_MODEL`.
`dp-auto` applica poi privacy, rischio e contestazioni e firma la review. I
verdetti incerti passano a `HELD_NO_VERDICT`; gli altri fatti senza un piano di
evidenze ufficiali supportato restano fuori dalla proiezione. I rifiuti non
cancellano nulla. Il percorso del Senato resta invariato.

### Verifica fattuale automatica

Il lane accetta i tipi fattuali del vocabolario canonico; esclude giudizi,
generalizzazioni retoriche, previsioni elettorali e attribuzioni di motivazioni.
Un tipo ammesso non basta da solo: senza un template di evidenze supportato il
candidato resta in HOLD. Il modello ordinario è sempre uno solo:
`opencode-go/deepseek-v4.1-flash`. Soltanto i casi incerti richiedono il processo
aggiuntivo `2+1` e rimangono in HOLD; non esiste una doppia verifica universale.

La validazione delle prove richiede da due a dodici record ufficiali, URL e hash
univoci, almeno due `source_id`, editori distinti e gruppi di provenienza
dichiarati. Più endpoint dello stesso editore/API non costituiscono conferme
indipendenti. Editori distinti sono riscontri cross-publisher, non indipendenza
automatica: la metodologia condivisa deve essere esplicitata e non conteggiata
due volte. Il dossier pubblico conserva riferimenti e hash, non copia i corpi.

Il precedente candidato sull'appartenenza dei tre partiti del centrodestra
italiano non ha un template daily supportato e resta in HOLD. Le query Europarl
generiche rimangono disponibili per la ricerca, ma non sono un percorso di
verdetto automatico finché non esiste un piano con editori indipendenti.

Il template operativo aggiunto per dicembre 2026 riguarda la dichiarazione
sugli sbarchi. Acquisisce il cruscotto del Ministero dell'Interno al 30 novembre
2023 (152.272 arrivi gennaio-novembre), il cruscotto al 30 novembre 2026
(29.170 nello stesso periodo) e il rapporto UNHCR di ottobre 2026 (26.808
arrivi gennaio-ottobre). I primi due valori Ministero danno una diminuzione
omogenea dell'80,84%. Il rapporto UNHCR dichiara come fonti sia il Ministero
dell'Interno sia il monitoraggio UNHCR: è registrato in un gruppo di provenienza
distinto come corroborazione cross-publisher, non come misurazione pienamente
indipendente. Il prompt vieta il doppio conteggio. I PDF sono acquisiti con
`SafeEvidenceFetcher`, hashati
integralmente e il solo testo della prima pagina è estratto con `pdftotext
-layout` entro il limite di un megabyte. Se il PDF, il parser, il valore atteso
o una delle fonti non sono disponibili, non viene chiamato il modello e il caso
resta in HOLD. Il template è limitato a dichiarazioni di dicembre 2026; periodi
successivi richiedono fonti aggiornate e un template versionato.
Il salvataggio del verdetto è rifiutato se la spiegazione non riconosce il
riscontro UNHCR e la sua base dati mista; il dossier pubblico conserva gruppo
di provenienza e nota metodologica per ciascun riscontro.

### Il pilota del Senato legge la cattura durevole

Il profilo del Senato faceva due letture di rete a ogni export: il resoconto
Akoma da `raw.githubusercontent.com`, verificato con l'hash, e la scheda della
persona su `dati.senato.it`. Il 4 dicembre 2026 entrambe rispondono (XML con
l'hash atteso, scheda con redirect 302 seguito), quindi il dossier non è
cambiato. Resta il fatto che una pubblicazione appesa a due host esterni si
svuota da sola se uno dei due tace. Ora il resoconto si legge dal corpo durevole
già verificato (`content_capture` + `CaptureBodyStore`, hash `1cb2b5fc…`) e la
scheda è un controllo in più, non una condizione: se non risponde, il legame con
la persona resta provato dall'URI ufficiale `dati.senato.it/osr/Persona/<did>`
più il cognome registrato nella seduta.

### Le righe storiche non si ripubblicano da sole

L'archivio `dp638_legacy` (282 righe) e i 12 `statement_candidate` rimasti `HELD`
non passano dal revisore automatico: le catture storiche non hanno una riga
`content_capture` nel formato nuovo, non esiste un record diritti per le loro
fonti e i 12 HELD del 25–26 ottobre 2026 sono estratti di documenti e righe
procedurali senza persona attribuita. Recuperarli richiede una migrazione
dedicata; finché non c'è, restano privati.

### La catena delle 29 fonti

`dichiarazioni_pubbliche.daily_machine` legge le 29 fonti di
`config/daily-sources.v1.json` e, per ogni contenuto nuovo, crea la riga
`source` e `content_item`, registra l'autorità di rilevanza
(`DOCUMENTED_PUBLIC_ACTIVITY`), registra il record diritti privato della fonte,
cattura il corpo durevole e ne estrae le citazioni esatte. Prima dell'export
considera anche i candidati fattuali del giorno: i contenuti già catturati non
vengono riacquisiti, i fatti senza evidenze supportate restano HOLD e quelli
verificati passano a `dp-auto`. Il giornale `daily_run` conserva la cronologia
delle ripetizioni della stessa data. Se una fonte o il modello non risponde,
la corsa registra il degrado senza inventare un verdetto.

- **Modello**: CLIProxyAPI sul MiniPC, solo loopback `http://127.0.0.1:8317/v1`,
  `opencode-go/deepseek-v4.1-flash`. La chiave non sta in un file: il servizio la
  passa con `secret env CLIPROXYAPI_KEY_SERVIZI`. Un host diverso dal loopback o
  un id di modello diverso da quello richiesto fanno fallire la chiamata
  (`DP638_MODEL_ROUTE_NOT_LOOPBACK`, `DP638_MODEL_ROUTE_MISMATCH`). Il gateway
  risponde con l'id a monte senza prefisso del fornitore: è ammesso solo
  `<fornitore>/<id>`. Un fatto ordinario usa un solo modello e una sola
  operazione `VERDICT`; il secondo controllo `2+1` è riservato ai casi incerti.
- **Diritti**: decisione owner del 4 dicembre 2026 (RSS e YouTube, citazione
  testuale con link, autore, data e fonte). Il record privato vale un anno,
  policy `dp638-public-feed-owner-20261204`, usi `FETCH`, `STORE_BODY`,
  `PARSE_TEXT`, `EXTRACT_CANDIDATES`, `RESEARCH_CAPTURE_PRIVATE`, `LINK_PUBLIC`,
  `QUOTATION_EXCERPT_PUBLIC`.
- **Attribuzione**: prima di salvare, `attribution_holds` rifiuta il nome
  dell'editore, della testata o del sito, un cognome che non compare accanto
  alla citazione e una citazione storica (lettera, libro, autore del passato,
  anno prima del 1990). La frase resta nel database privato come
  `HELD_NO_SPEAKER`; niente nome inventato e niente data sbagliata.
- **YouTube**: il testo viene dai sottotitoli pubblici
  (`yt-dlp --write-auto-subs --write-subs --sub-langs it.*,it,it-orig`), non
  dalla descrizione. Un video senza sottotitoli viene saltato.
  Con il pacchetto PyPI, installare `yt-dlp[default]` (include `yt-dlp-ejs`
  nella versione compatibile); il fetcher abilita Node se disponibile. Vedi
  [guida EJS ufficiale](https://github.com/yt-dlp/yt-dlp/wiki/EJS).
- **Quanti al giorno**: `limits.max_items_per_run` in
  `config/daily-sources.v1.json` è 30 dal 4 dicembre 2026. Con 20 il primo giro
  reale ha pubblicato 2 dossier, con 30 la media sale a 5. Il servizio comprende
  anche la proiezione editoriale dei candidati degli ultimi 30 giorni (fino a 500
  righe). Il 10 dicembre l'acquisizione è terminata in circa 33 minuti, ma il
  vecchio limite di 40 minuti è scaduto durante la proiezione. `TimeoutStartSec`
  è quindi 90 minuti. È un limite runtime, non un'autorizzazione a saltare i gate:
  fatti senza verdetto e candidati già bloccati dal preflight privacy vengono
  saltati prima della lettura dei corpi privati. Il timer delle 12:00 esegue il
  servizio una volta al giorno, quindi il numero del giorno è quello che quel
  giro produce.
- **Pubblicazione**: invariata. `dp-auto` in `daily_source_editor` rilegge la
  cattura, l'offset esatto, la persona, il link HTTPS, la data, i diritti
  correnti, la privacy e le contestazioni; pubblica le opinioni e i fatti che
  hanno superato verdetto singolo autorizzato, ricevuta, evidenze e review
  autenticata. I casi incerti restano privati.

### Perdita accidentale di un corpo

Dopo aver applicato la migrazione `20261207-add-capture-body-loss-event.sql`,
usare `python3 -m dichiarazioni_pubbliche.capture_body_loss --help` con
`PYTHONPATH=poc`. Fornire ID cattura, ID contenuto, SHA-256 originale,
data dell'incidente e riferimento alla prova. Il comando verifica che il corpo
manchi e registra `BODY_LOST` con data di registrazione corrente e data
dell'incidente nella ricevuta; la cattura resta con impronta, data e percorso
originali, in stato `QUARANTINED`. Non è un purge. Una ricattura è una nuova
versione; la perdita non autorizza automaticamente diritti, estrazione o
pubblicazione. Se il corpo originale ricompare, serve una verifica separata.
