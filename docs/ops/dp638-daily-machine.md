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

### Ordine obbligatorio di rollout SINGLE_MODEL

Il codice che scrive agreement = 'SINGLE_MODEL', check_pass = NULL e
model_calls = 1 non deve essere eseguito contro lo schema precedente.
L'ordine sul MiniPC è quindi vincolante:

1. Nel checkout runtime ~/Code/DichiarazioniPubbliche.it eseguire
   git pull --ff-only origin main; verificare che lo SHA sia il commit
   approvato e che il worktree sia pulito. Non copiare file manualmente.
2. Eseguire deploy/ops/backup.sh; verificare SHA-256 del dump e fingerprint
   della proiezione.
3. Eseguire deploy/ops/restore_drill.sh su un database usa-e-getta e applicare
   la migrazione al clone. Verificare compatibilità dei dati ripristinati e
   accettazione della forma SINGLE_MODEL.
4. Per la prima build impostare DP638_RELEASE_GIT_SHA al commit approvato nel
   gestore systemd; preparare la release immutabile dallo stesso commit e
   verificare hash, readback e rollback prima di attivarla. Dopo DP481 verify
   positivo, rimuovere il pin con systemctl --user unset-environment
   DP638_RELEASE_GIT_SHA.
5. Con i timer della macchina giornaliera ancora disabilitati e nessuna corsa
   attiva, applicare la migrazione al database live. Verificare nullable
   check_pass, model_calls >= 1 e il vincolo di forma SINGLE_MODEL.
6. Installare le unità systemd del commit approvato, eseguire
   systemctl --user daemon-reload e confrontare i file installati con quelli
   del repository. Verificare anche gli hook Healthchecks OnFailure e
   OnSuccess.
7. Attivare la release immutabile, verificare current e il rollback
   disponibile, quindi eseguire una corsa completa autorizzata e il readback
   HTTP della nuova proiezione.
8. Abilitare i timer health, source-poll, source-poll-daily e worker;
   verificare per ciascuno is-enabled, is-active e la prossima esecuzione.
   Il timer public-release è separato e deve restare operativo.

Non avviare la pipeline SINGLE_MODEL tra i passaggi 4 e 5. Se la migrazione
live fallisce, lasciare i quattro timer disabilitati e usare il rollback
documentato; non tentare una scrittura compatibile con il vecchio schema.

Il backup e il restore drill includono tutte e quattro le nuove tabelle. La
schedulazione giornaliera e la pubblicazione automatica sono gestite dai
servizi DP638 descritti sotto; il restore drill non attiva timer né pubblica.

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


## Evidenze e review editoriale

I dettagli sui contratti delle fonti, il percorso `dp-auto`, la verifica fattuale, la provenienza delle evidenze, le acquisizioni storiche e la gestione della perdita dei corpi sono documentati in [DP638 — evidenze e review editoriale](dp638-evidenze-e-review.md).
