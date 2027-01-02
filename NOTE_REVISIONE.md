# Service Zima — Note revisione Fase 1 + Fase 2

Data revisione: 2026-12-21
Cartella app: `X:\AppData\service_zima` (nel container: `/app`; host `/DATA/AppData/service_zima`)

## Backup
Prima delle modifiche è stato creato il backup completo in:

`X:\AppData\service_zima\backup\pre_revisione_20261221\`

Contiene: `app.py`, `maintenance.py`, `storage.py`, `system.py`, `czkawka_parser.py`, `home_links.json`, `nightly_scan.json`, `nightly_scan_history.json`.

Per tornare indietro: copiare questi file sopra gli originali in `X:\AppData\service_zima\` e riavviare il container.
(Attenzione: `nightly_scan_history.json` attuale è compattato; il backup contiene la versione originale da 909 KB.)

## File modificati
- `app.py`
- `maintenance.py`
- `storage.py`
- `nightly_scan_history.json` (compattato: da ~909 KB a ~73 KB)
- Creato questo file di appunti

Non modificati: `system.py`, `czkawka_parser.py`, compose/Dockerfile, progetto `spazio_dischi`.

## Modifiche principali

### Scansione notturna
- `nightly_scheduler()` avvia solo se l'orario `HH:MM` pianificato cade tra un controllo e il successivo.
- L'ultima data eseguita è persistita in `nightly_scan_state.json`: un riavvio dopo l'orario pianificato NON avvia più la scansione.
- Se all'orario pianificato è già in corso un'altra scansione, la notte viene saltata.
- Storico mantenuto in memoria (non riletto ogni 5 s); scrittura atomica di config, storico e `home_links.json`.
- Storico: max 10 esecuzioni, max 30 gruppi salvati per disco.
- UI: stati tradotti in italiano (`completata`, `annullata`, `errore`, `saltato`), checkbox/orario non sovrascritti mentre li modifichi.
- Riquadro risultati **chiuso di default**: si apre solo con “Mostra risultati ultimo scan” (un secondo clic lo chiude). Se è aperto e la scansione finisce, si aggiorna da solo.
- Nuovo endpoint: `GET /api/nightly-scan/results` (ultima esecuzione completa).

### Sezione Report
- Elenco ordinato per data, con indicatore visivo di esito (icone SVG inline, non caratteri): ✓ successo, ✗ errore, orologio animato se in corso, ? sconosciuto; l'esito completo e data/ora sono nel `title` del pulsante.
- Pulsanti più grandi, con nome del report e data; durante l'esecuzione una barra azzurra indeterminata (3 px, animata) scorre sul bordo inferiore del pulsante.
- Visore con righe colorate: `INIZIO BACKUP` e `ESITO` positivo in azzurro, `ESITO` negativo ed errori in rosso.
- `GET /api/reports` restituisce anche `items` (nome, dimensione, `mtime`, stato) e `report_dir` (resta `files` per compatibilità).
- Nuovo helper `report_status()` in `app.py`: legge solo la coda del report (64 KB) e ricava lo stato dall'ultimo evento (`INIZIO BACKUP` → in corso, `ESITO ... SUCCESSO` → ok, `ESITO ... ERRORE/NON MONTAT` → errore).
- Progresso reale: gli script generati dal cron scrivono `report_<nome>.progress` (riga `START` con sorgente/destinazione, poi **tutto** l'output di rsync: il progresso va su stdout, gli errori su stderr). Nel report finisce solo il riepilogo filtrato (stats ed errori, righe `NN%` escluse) più l'ESITO.
- Nuovo endpoint `GET /api/report_progress?name=...` (`maintenance.read_report_progress`): legge la coda del `.progress` e ricava copiati, percentuale, velocità, ETA e destinazione (il totale è derivato da copiati/percentuale). `fresh` = file aggiornato negli ultimi 5 minuti.
- UI: pannello **Backup attivo** a destra del visore, aggiornato ogni 2 s solo mentre il report selezionato è in corso; barra determinata con `copiati / totali`, velocità ed ETA; per gli script vecchi (senza `.progress`) barra indeterminata con avviso.
- Nota: i cron già configurati non cambiano da soli - vanno ricreati dall'app perché lo script scriva il file `.progress`.

### Sezione Cestini
- La UI ora usa gli endpoint modulari `GET /api/trash/scan` e `POST /api/trash/empty` (`maintenance.scan_trash` / `empty_trash`) invece dei vecchi `/api/trash_scan` e `/api/trash_empty` inline, rimossi insieme al wrapper `TRASH_PATHS`/`_DynamicTrash`.
- Scansione: per ogni cestino file contati, dimensione, file non leggibili e prime 8 voci (con totale voci); totale complessivo.
- Svuotamento: lock `_trash_lock` (niente doppie esecuzioni), elenco dei cestini svuotati e degli errori per voce; l'UI mostra "successo" solo se non ci sono errori (prima diceva sempre successo anche se `find` falliva).
- `storage.get_dynamic_trash_paths()` deduplica per inode (`st_dev`, `st_ino`): la stessa cartella vista come `/media/X/.trash` e `/DATA/.media/X/.trash` compare una volta sola.
- UI a schede per cestino (percorso, dimensione, file, voci in evidenza), cestini vuoti attenuati e totale complessivo; l'output di svuotamento resta nel riquadro terminale sotto.

### Sezione Backup → "Prepara Script per Cron"
- La sezione non esegue più backup: genera lo script da incollare nel Cron di ZimaOS.
- Rimosso il backup live legacy: `run_job_thread`, `job_state`/`job_lock`/`job_log_lines`, `append_job_log`, `/api/start`, `/api/status`, `/api/backup/cancel`, log in diretta e relativi pulsanti ("Avvia Adesso", "Ferma Backup") e controlli di spegnimento collegati.
- Lo script generato da `build_cron_command` gira ora in **primo piano** (`bash -c '...'`, niente `nohup ... &`) e termina con l'exit code reale di rsync: il Cron mostra l'esito vero, non un sempre-OK.
- Progresso: tutto l'output di rsync va in `report_<nome>.progress`; nel report solo il riepilogo filtrato (stats ed errori, righe `NN%` escluse) più l'ESITO.
- Restano inutilizzate le funzioni "nuove" di `maintenance.py` (`start_backup`, `generate_cron_snippet`, `get_backup_status`): consolidamento rinviato (Fase 3).
- Generatore JSON per l'Import dell'app Cron (schema dall'Export `cron_export_2026-12-22.json`): campi nome task, categoria, pianificazione (giornaliera/settimanale/cron libera), oltre a origine/destinazione/modalità. Output `{"version":1,"exported_at":<ms>,"tasks":[{name,command,type:"cron",cron_expr,category}]}` con pulsante "Copia JSON". Da verificare se l'Import del Cron aggiunge o sostituisce i task (prove su cartelle test).

### Cache hash SQLite
- File: `integrato_cache/service_zima_hash_cache.sqlite3` (~545 MB).
- Aggiunta colonna `last_used` (migrazione automatica).
- Pulizia periodica in background: parte ~2 minuti dopo l'avvio, poi ogni 24 h (se una scansione è in corso, riprova dopo 1 h).
- Rimuove: record di file non più esistenti **solo se il relativo volume è montato** (volumi smontati preservati), record non usati da 90 giorni.
- `last_used` aggiornato al riuso dell'hash (max una scrittura ogni 7 giorni per file).
- `VACUUM` + checkpoint WAL se vengono rimosse almeno 500 righe e non è in corso una scansione.

### Backup e sicurezza
- Retrocompatibilità UI/layout mantenuta.
- `maintenance.py`: `_BACKUP_STATE["running"]` viene sempre resettato in `finally`; mount ricontrollati prima e durante il worker rsync (ogni ~10 s); report salva anche in caso di errore.
- Anche il backup legacy (`run_job_thread`) ricontrolla i mount durante l'esecuzione.
- **Volumi di rete**: restano visibili/selezionabili in Backup, ma sono bloccati:
  - SPOSTA se origine o destinazione sono su volume di rete;
  - SINCRONIZZA (`--delete`) se la destinazione è su volume di rete;
  - cron e azioni distruttive duplicati (`require_destructive=True`) su rete.
- Quarantena unificata a `.service_zima-quarantine` (app, maintenance, czkawka_parser).
- Czkawka: impostati esplicitamente `XDG_CONFIG_HOME` (`czkawka_config`) e `XDG_CACHE_HOME` (`czkawka_cache`).

### Robustezza e pulizia codice
- `do_GET`/`do_POST` con gestione errori globale → JSON 500; JSON malformato → 400 JSON; body oltre 5 MB → 413 JSON; `Content-Length` non valido → 400.
- `du` in `/api/trash_scan` protetto da try/except e timeout.
- `home_links.json` e storico corrotti gestiti con fallback; validazione minima home links.
- Rimossi blocco governor CPU duplicato in `set_cpu_profile` e definizioni duplicate cache Docker.
- `SMART_CACHE_TTL_SECONDS` da 86400 a 180 s.
- `storage.save_config` atomico.
- Aggiunto `storage.is_network_path(path)`.

## Verifiche già eseguite
- Controllo sintassi Python su `app.py`, `maintenance.py`, `storage.py`, `czkawka_parser.py`, `system.py`.
- Controllo sintassi JavaScript della pagina con Node (`node --check`).
- Test automatici (con Python portatile in temp) su: storico/cache, scheduler, config, home links, cache hash (incluso cleanup), blocchi rete.
- Test non eseguiti nel container reale: le modifiche sono state verificate su Windows con Python 3.12/Node 22 portatili.

## Deploy / uso
```bash
sudo docker restart service_zima
```
- Al primo avvio dopo il deploy, ~2 minuti dopo parte la pulizia cache (può richiedere qualche minuto).
- La CI/CD del compose esegue `apt-get` e controllo Czkawka a ogni avvio (comportamento preesistente).
- `nightly_scan_state.json` viene creato al primo avvio schedulato riuscito.

## Checklist test su due macchine
- [ ] Dopo riavvio dopo l'orario pianificato: nessuna scansione immediata.
- [ ] Scansione avviata manualmente e cambio orario/checkbox: i campi non vengono sovrascritti.
- [ ] Risultati ultimo scan visibili solo cliccando il pulsante; chiusi al refresh.
- [ ] Storico in italiano; nuovo giro salva max 30 gruppi per disco.
- [ ] Backup: volumi di rete visibili; SPOSTA/SINCRONIZZA rifiutati con messaggio chiaro; backup normale consentito.
- [ ] Smontaggio disco durante backup: operazione interrotta con errore (se testabile).
- [ ] Pulizia cache hash: log/DB coerenti; volumi scollegati non perdono record.
- [ ] `/api/trash_scan`, `/api/reports`, `/api/report_read` non rompono la pagina.

## Punti aperti (aggiornato 2026-12-25)
- Avvio container: ogni riavvio il `command` del compose rifa' `apt-get update` (~10 MB di liste) e `apt-get install` anche se i pacchetti (`bash`, `util-linux`, `rsync`, `findutils`, `smartmontools`, `curl`, `ca-certificates`) sono gia' presenti. Saltare l'apt quando i comandi esistono gia' (es. `command -v rsync smartctl curl >/dev/null || apt-get ...`), sia nel compose attivo `custom__ebc9lcbj` sia in quello dei pacchetti.
- Rafforzare autenticazione/CSRF (il controllo `Origin` scatta solo se l'header e' presente; `app.py` righe ~2302-2303).
- Pulizia residua (dopo il consolidamento del 25/12 in `X:\AppData\service_zima_archivio\`): `__pycache__/` (10 `.pyc` per Python 3.11/3.12/3.14), `.cache/`, `icone/Thumbs.db` (24/12 22:21), file temporaneo rsync orfano in `\\ZIMAOSYOGA\Usb_1Tb\Backup\AppData\kyoo-fresh\images\.5945...KgSVYI` (786.432 B, 24/12 10:31), script temporanei in `X:\tmp` (`build_package_1433.py`, `verify_package_1434.py`, `test_build_cron.py`, `cron_cmd_*.txt`, `cmd_backup_appdata_bg.txt`). Backup datato prima di ogni rimozione.
- `X:\AppData\service_zima\docker-compose.yml` obsoleto (`name: custom__p2ruzgq8`, bind `/DATA/AppData/service_zima_v1.4.1`): allineare al compose attivo `custom__ebc9lcbj` (bind `/DATA/AppData/service_zima`) o rimuoverlo.
- Task Cron `Backup Immich`, `Backup Navidrome` e `Pulizia settimanale Docker` usano ancora comandi sincroni con lock file: se superano i 2 minuti di timeout vanno rigenerati/portati a `setsid` come `Backup AppData` e `Backup apps Yaml`.

### Voci chiuse il 2026-12-25
- Password fuori dal compose (v1.4.1): `PANEL_PASS` presente solo in `X:\AppData\service_zima\.env` (LF, non mostrata), caricata dal `command` con `set -a && . /app/.env && set +a`; compose attivo senza `PANEL_PASS`; pacchetti con segnaposto `PANEL_PASS=cambiami123`.
- Fase 3/4 (consolidamento moduli, estrazione UI, rimozione codice morto): chiuse; moduli attuali `app.py`, `storage.py`, `maintenance.py`, `czkawka_parser.py` (nessun `system.py`).
- Pianificazione backup "in casa": decisa l'adozione dei task dell'app Cron con lo script generato dalla UI (v1.4.3.4: avvio in background con `setsid`, lock atomico per task, esito nel report).
- `backup/pre_revisione_20261221`: non esiste piu' (verificato 25/12).
- `import re` prima dello shebang: non presente (`app.py` riga 1 `#!/usr/bin/env python3`, riga 2 `import re`).
- Cron "Pulizia settimanale Docker" (verifica 25/12): task attivo (`2da54f1826a9935a`, `0 4 * * 0`, prossimo 27/12 04:00), 9 run nel log tutti `completed` (86-444 ms), ultimo 25/12 10:48:47; report `report_pulizia_docker.txt` presente in `\\ZIMAOSYOGA\Usb_1Tb\Backup\Report` (198 B, `ESITO: COMPLETATO CON SUCCESSO`, 0B reclamati). Da confermare il primo run schedulato di domenica 27/12 04:00. Nota: `report_status()` non riconosce `INIZIO PULIZIA DOCKER` come "running" (nessun `.progress`), ma il comando dura meno di 1 secondo.

- Consolidamento versioni e backup (25/12): creato `X:\AppData\service_zima_archivio\` con riferimento pulito `v1.4.3.4`, snapshot deduplicati, manifest SHA-256 e `INDICE_REVISIONI.md`; rimosse le 8 cartelle versioni in `X:\AppData\` e `X:\AppData\service_zima\backup\` (dettagli nella sezione in coda).

## Migrazione disco USB 1TB NTFS → ext4 e VM HomeAssistant (2026-12-22)

Contesto: `/dev/sdg1` (label `Usb 1Tb`, prima NTFS) riformattato ext4; la VM HomeAssistant usa una catena di snapshot gestita da `zima-vm-extras`.

### Migrazione del disco
1. Copia della VM: `sudo rsync -aHAXS /media/Usb_1Tb/VM /DATA/tmp/vm_export/`
2. Verifica (nessun output = copia identica): `sudo rsync -aHAXS --dry-run --itemize-changes /media/Usb_1Tb/VM /DATA/tmp/vm_export/`
3. `sudo umount /media/Usb_1Tb` → `sudo mkfs.ext4 -L Usb_1Tb /dev/sdg1` → `sudo mount /dev/sdg1 /media/Usb_1Tb`
4. Struttura: `sudo mkdir -p /media/Usb_1Tb/{Backup,Backups,VM,zima-vm-extras-snapshots,.trash}`
5. Ripristino: `sudo rsync -aHAXS /DATA/tmp/vm_export/VM/ /media/Usb_1Tb/VM/`
6. Verifica immagine: `sudo qemu-img check /media/Usb_1Tb/VM/HomeAssistant-full.qcow2`

Note:
- `.zimaos_storage.json` NON va ripristinato (contiene `volume_id`/`fs_type` vecchi): ZimaOS lo rigenera.
- Il device cambia nome (`sdg1`, non più `sda1`): verificare sempre con `lsblk` prima di formattare.
- La copia `/DATA/tmp/vm_export` non va cancellata finché la VM non è verificata.

### VM che non parte dopo la migrazione
Sintomo:
```
error: Cannot access backing file '/DATA/AppData/zima-vm-extras/snapshots/<uuid>/auto-20261214-155730-sdc-1.qcow2'
       of storage file '.../auto-20261221-160841-sdc-0.qcow2': No such file or directory
```
Causa: il config della VM (XML di libvirt) ha una catena di `backingStore` cached che sotto l'immagine completa punta a file vecchi, finiti sul disco riformattato. L'immagine non è danneggiata.

Diagnosi (in ordine):
```bash
sudo qemu-img info --backing-chain /DATA/AppData/zima-vm-extras/snapshots/<uuid>/<overlay attivo>.qcow2
sudo virsh dumpxml <vm> | grep -n -A4 backingStore
```
Se la catena reale è integra ma il XML elenca file mancanti → coda obsoleta.

Fix (rimozione della coda obsoleta dal XML, immagini intatte):
```bash
sudo virsh dumpxml <vm> > /tmp/vm.xml
sudo awk 'NR<69||NR>84' /tmp/vm.xml > /tmp/vm_new.xml   # adattare i numeri di riga
sed -n '64,73p' /tmp/vm_new.xml                          # controllare la cucitura
sudo virsh define /tmp/vm_new.xml && sudo virsh start <vm>
```
(`diff` non esiste su ZimaOS: usare `sed`/`wc -l` per verificare.)

Altri appunti:
- `virsh shutdown` può non fare nulla (nessun handler ACPI in HomeAssistant OS): spegnere da dentro HA (Impostazioni → Sistema → Spegni host). `virsh destroy` solo come ultima risorsa (rischio corruzione DB).
- `zima-vm-extras` fa snapshot automatici (`/DATA/AppData/zima-vm-extras/schedule.json`: ogni 24 h, tiene 3) e consolida la catena in `<vm>-full.qcow2`.
- Dopo la migrazione: `sudo virsh autostart <vm>` per l'avvio automatico.
- Lezione: dopo aver riformattato un disco con catene di snapshot, controllare subito il `backingStore` nel XML prima di avviare la VM.

## Aggiornamento 2026-12-22 (backup, Cron, Report)

### Filtro report e rsync incrementale
- `app.py` (`build_cron_command`): filtro del report corretto in `grep -v -E "^ *[0-9.,]+[kKMGTP]?B? +[0-9]+% |^START "`. Prima `[kMGTP]?` non copriva la `K` maiuscola (`516.24K`) né le unità a due lettere (`4.19MB`), e la riga `START ...` del `.progress` finiva nel report.
- Opzioni rsync del generatore (`sync`, `move`, `backup`): `-rh` → `-rht`. Senza `-t` i file copiati prendevano la data di copia e il giro successivo li ricopiava tutti; con `-t` il primo run riallinea i timestamp e i successivi sono incrementali (0 file trasferiti).
- `maintenance.py` (`read_report_progress`): regex estesa a `[kKMGTP]` e aggiunta voce `"K": 1000` in `_PROGRESS_UNITS` (le righe in KB non venivano lette, con rischio `KeyError` sulla `K`).
- `app.py` (`build_cron_command`): nel ramo di errore/disco non montato ora vengono scritti `INIZIO` ed `ESITO: DISCO NON MONTATO O CARTELLA ASSENTE` nel report ed esce con codice 1 (prima stampava solo su stdout e il tab Report manteneva l'ultimo successo verde); `R` e `P` sono definiti prima dell'`if`.

### Task Cron aggiornati
- `Backup Origine backup test` (id `766f7b9e5ae514e7`, ricreato il 22/12 dopo la rigenerazione): usa il generatore aggiornato, incluso il ramo di errore che scrive `INIZIO`/`ESITO` nel report; testato con file aggiunti all'origine (primo Run 2 file/2.19 KB trasferiti, Run successivo 0 file) e con due backup in corso insieme.
- `Backup Immich Foto e Video` (id `5d1f484e1c8160a0`): comando aggiornato a mano perché include passaggi custom non generabili dall'app. Ora: filtro nuovo, esecuzione in primo piano (niente `nohup ... &`), `exit $rc`, lock `/tmp/immich_bkp.lock`; invariati dump `docker exec immich-postgres pg_dumpall | gzip` in `Immich_DB/immich_db_AAAA-MM-GG.sql.gz` con pulizia backup >7 giorni e `rsync -rth --stats --modify-window=1 --delete`. In caso di errore o disco non montato scrive `ESITO:` nel report ed esce con codice ≠ 0.
- `Backup Navidrome` (id `e4909b94d59b67cc`): comando aggiornato a mano con le stesse regole; lock `/tmp/navidrome_bkp.lock`, controllo mount su `/media/SEAGATE_2TB` e `/media/Usb_1Tb`, `rsync -rth --delete`.
- I task Cron devono restare in stato `running` (non `paused`): da `paused` il Run manuale non parte. Schedulazioni invariate: Immich 03:00, Navidrome 04:00, Origine test 03:00.
- Verifiche reali: Navidrome 20:37:46→20:37:53 (0 file, success); Immich 20:39:13→20:39:43 (dump DB 202 MB + 2 file/1.09 MB, success); nuovi blocchi report senza righe `%`/`START`. I blocchi vecchi nei file report restano con righe `%`/`START` (i report sono append-only).

### UI Report — aggiornamento stato e backup simultanei
- `showTab("reports")` avvia `loadReports(true)` ogni 2 s (solo mentre il tab è aperto; fermato cambiando tab).
- `loadReports(quiet)` aggiorna i pulsanti con i pallini/barre; più backup in corso mostrano più pallini arancioni animati. Il pannello "Backup attivo" mostra solo il progresso del report selezionato.
- `pollReportProgress` non usa più la soglia `fresh` di 300 s per fermarsi: quando lo stato del report passa da `running` a `ok`/`error`, il polling si ferma, il pannello si svuota e il contenuto viene ricaricato; il pulsante torna verde da solo entro ~2 s.
- Verificato in browser sul NAS: stato verde automatico a fine run e due pallini arancioni simultanei con due backup in corso.

### Backup delle modifiche
- `backup/pre_modifica_regex_20261222/`
- `backup/pre_fix_rsync_20261222/`
- `backup/pre_fix_cron_immich_navidrome_20261222/` (`tasks.json`, `immich_command.txt`, `navidrome_command.txt`)
- `backup/pre_fix_report_polling_20261222/`
- `backup/pre_fix_mount_report_20261222/`
- `backup/pre_note_update_20261222/`
- `backup/pre_note_update_20261222_2/`

### Punti aperti
- Avvio container: ogni riavvio il `command` del compose rifà `apt-get update` (~10 MB di liste) e `apt-get install` anche se i pacchetti (`bash`, `util-linux`, `rsync`, `findutils`, `smartmontools`, `curl`, `ca-certificates`) sono già presenti. Saltare l'apt quando i comandi esistono già (es. `command -v rsync smartctl curl >/dev/null || apt-get ...`), sia nel compose attivo `custom__ebc9lcbj` sia in quello dei pacchetti.

## Aggiornamento 2026-12-23 (fuso orario, fix `/media`, esclusioni notturne)

### Fuso orario del container
- Aggiunta `TZ=Europe/Rome` alla configurazione del container `service_zima`; verificato dopo il riavvio: `sudo docker exec service_zima date` → `Tue Dec 22 23:35:44 CET 2026`.
- Prima il container girava in UTC: lo scan pianificato alle `01:00` partiva in realtà alle `02:00` italiane (conferma: `nightly_scan_state.json` con mtime host `02:00:10` per un run registrato alle `01:00:10`).

### Fix ricerca duplicati in cartella singola e scansione notturna
- Bug: in `run_single_folder_duplicate_scan` il filtro `skip` includeva `media` e confrontava i componenti del percorso assoluto: ogni file sotto `/media/<disco>` veniva scartato. Effetto: scansione notturna e "cerca duplicati in una cartella" (Integrato SHA-256) davano sempre 0 gruppi sui dischi esterni.
- Fix: filtro sui componenti del percorso relativo alla radice; `.media` escluso solo come primo componente (cioè dentro `/DATA`). `.trash`, `$RECYCLE.BIN`, `System Volume Information`, `.service_zima-quarantine` e `lost+found` restano esclusi ovunque.
- Backup: `backup/pre_fix_media_skip_20261222/`.
- Test: `/media/Usb_1Tb/zz_test_dup` con due file identici → 1 gruppo, riferimento `a.txt` e copia `b.txt` (prima: 0 gruppi).

### Esclusioni della scansione notturna
- Nuova costante `NIGHTLY_DEFAULT_EXCLUDES`: `/DATA/.docker/overlay2`, `/DATA/.media`, `/DATA/AppData/service_zima/backup`.
- `inventory_files(..., exclude_paths)`: le cartelle escluse vengono potate durante `os.walk` (non percorse né conteggiate).
- `_excludes_for_root`: un'esclusione vale solo se sta dentro la radice e non coincide con essa (una selezione esplicita resta rispettata).
- `nightly_scan.json` supporta `exclude_paths` (lista opzionale); il salvataggio di abilitazione/orario dalla UI non la cancella. I default valgono anche senza la chiave.
- Backup: `backup/pre_exclude_overlay2_20261222/`.
- Motivo: su `/DATA` il run del 22/12 dava 238.877 gruppi / 506.895 copie in 1370 s, quasi tutti layer Docker (`overlay2/.../diff` vs `.../merged`). WizTree su `X:`: 2,30M file, di cui 1,17M in `.media` e ~650k in `overlay2`.
- Primo run dopo le esclusioni in corso il 23/12: SEAGATE_2TB con 717.690 candidati, misurati 120 file/s → ~97 min per quel disco; totale stimato 3-4 h (cache hash vuota sui dischi esterni). I run successivi saranno più rapidi.

## Aggiornamento 2026-12-23 (test automatici e Fase 5)

### Esito della scansione del 22/12 sera
- Run manuale 22/12 23:57:42 → 23/12 03:10:10 (3h 12m), completato.
- `/DATA`: 16.240 gruppi / 27.449 copie / 44,4 s (prima: 238.877 / 506.895 / 1370,5 s).
- `SEAGATE_2TB`: 63.497 / 159.569 / 6343,4 s; `Usb_1Tb`: 15.378 / 30.187 / 5032,2 s; `sdd`: 17 / 17 / 34,4 s; `WD_4tb`: 2 / 3 / 93,4 s.
- Le esclusioni e il fix `/media` sono attivi; la cache hash ora è popolata sui dischi esterni.

### Test automatici (Fase 0)
- Creata `tests/` con `unittest` (solo libreria standard): `test_app_core.py`, `test_maintenance.py`, `test_storage.py`.
- Esecuzione nel container: `sudo docker exec service_zima sh -c "cd /app && python3 -m unittest discover -s tests -v"`.
- Coprono: classificazione volumi, percorsi sicuri/rete, mount, cestini, parsing `.progress`, stato report, esclusioni, scheduler, config notturna, storico, home links, scrittura JSON atomica.
- 45 test, tutti verdi (23/12).

### Fase 5 (punti aperti)
- `report_status`: un `running` viene declassato a `unknown` se il `.progress` non si aggiorna da 10 minuti, oppure (script senza `.progress`) se il report non cambia da 12 ore.
- URL Home: accettati solo `http://` e `https://` in `_normalize_home_groups`.
- Cestini: `empty_trash` conta i file rimossi (anche nelle sottocartelle), non le voci di primo livello; UI aggiornata.
- `/api/nightly-scan/results`: verificato che lo storico contiene solo run conclusi; `history[0]` è l'ultima esecuzione finita. Filtrare per `completed` nasconderebbe gli errori: nessuna modifica.
- Backup: `backup/pre_fase5_20261223/` (`app.py`, `maintenance.py`).

### Metodo di lavoro adottato
- Approccio intermedio (non rewrite): test prima, consolidamento modulo per modulo, vecchio codice rimosso solo quando il nuovo è verificato.
- Ogni step: backup datato → patch → controllo sintassi → test → riavvio → verifica sul campo; queste note vanno aggiornate ad ogni step.

### Fase 3 - consolidamento (step 1: backup modulare legacy)
- Rimossi da `maintenance.py`: `build_rsync_command` (usava `-ah`, incoerente con `-rht` dello script Cron), `generate_cron_snippet`, `start_backup`, `get_backup_status`, `_BACKUP_STATE` e l'import `shlex`.
- Rimossi da `app.py` gli endpoint `GET /api/backup/status`, `POST /api/backup/start`, `POST /api/backup/cron` (nessun uso nella UI).
- Grep di controllo: nessun riferimento residuo nei file di produzione.
- Backup: `backup/pre_fase3_1_20261223/`.
- Verifica: sintassi OK e 45 test verdi.

### Fase 3 - consolidamento (step 2: duplicati modulari legacy)
- Rimossi da `maintenance.py`: `start_duplicate_scan`, `get_duplicate_status`, `handle_duplicates_action`, `_scan_duplicates_czkawka`, `_scan_duplicates_python`, `_sha256_file`, `_DUP_STATE`, `_JOB_LOCK`, costanti `CZKAWKA_BIN`/`QUARANTINE_SUBDIR` e import inutilizzati (`hashlib`, `tempfile`, `datetime`). Docstring aggiornata. 24.169 → 13.844 caratteri.
- Rimossi da `app.py`: `POST /api/duplicates/scan-new`, `POST /api/duplicates/action-new`.
- Grep di controllo: nessun riferimento residuo.
- Backup: `backup/pre_fase3_2_20261223/`.
- Verifica: sintassi OK e 45 test verdi.

### Fase 3 - consolidamento (step 3: API modulari non usate dalla UI)
- Doppio check: nessun consumatore esterno degli endpoint modulari (riferimenti solo nei backup dell'app); la logica dischi è migrata nell'app standalone `spazio_dischi` (`X:\AppData\spazio_dischi\app.py`).
- Rimosso `system.py`: dopo la rimozione degli endpoint non aveva più consumatori (backup in `backup/pre_fase3_3_20261223/system.py`).
- Rimossi da `app.py`: `import system`; GET `/api/home-links`, `/api/volumes`, `/api/telemetry`, `/api/docker`, `/api/reports/settings`, `/api/reports/read`, `/api/reports/new-list`, `/api/browse/new`; POST `/api/cpu_profile`, `/api/mkdir/new`, `/api/reports/settings`, `/api/reports/delete`, `/api/post_install`.
- Rimossi da `maintenance.py`: `browse_directory`, `create_directory`, `get_report_settings`, `set_report_dir`, `list_reports`, `read_report`, `delete_report`, `run_post_install_action` (+ import `json`, `subprocess`). Restano `read_report_progress`, `scan_trash`, `empty_trash`, `_count_files`. 13.758 → 5.323 caratteri.
- Mantenuti come primitive senza chiamanti: `storage.save_config`, `storage.discover_block_devices`.
- Regressione colta dai test: il taglio aveva rimosso anche `_PROGRESS_RE`/`_PROGRESS_UNITS`, usati da `read_report_progress` (2 test in errore). Reinseriti; 45/45 verdi.
- Backup: `backup/pre_fase3_3_20261223/`.

### Fase 3 - consolidamento (step 4: primitive storage senza chiamanti)
- Doppio check: `save_config` e `discover_block_devices` erano definite solo in `storage.py`, senza chiamanti nei file di produzione (riferimenti solo nei backup).
- Rimossi da `storage.py`: `save_config`, `discover_block_devices`; import inutilizzati `tempfile` e `subprocess`.
- Backup: `backup/pre_fase3_4_20261223/storage.py`.
- Verifica: sintassi OK e 45 test verdi.

### Fase 4 - ristrutturazione app.py (step 1: estrazione UI)
- `HTML_PAGE` (righe 1967-3753, 1.787 righe di HTML/CSS/JS) spostato in `templates/index.html`.
- `app.py` legge la UI all'avvio con `load_html_page()`; placeholder `window.__HOME_INIT__` invariato. Rimosso `HTML_BYTES` (mai usato).
- Nuovo test `tests/test_ui_template.py` (file esiste, struttura HTML, placeholder).

### Fase 4 - ristrutturazione app.py (step 2: codice morto e wrapper duplicati)
- Doppio check: nessun riferimento residuo ai nomi rimossi (grep su produzione e test).
- Rimossi da `app.py`: classi `_DynamicDisks`/`_DynamicDiskIO` e costanti `DISKS`/`DISK_IO_DEVICES` (i 2 punti d'uso chiamano `storage.get_active_disk_paths`); `_is_path_within` (mai chiamata).
- Rimossi i wrapper che duplicavano `storage`: `get_report_dir`, `is_safe_path`, `get_disk_mount`, `is_disk_mounted`; i punti d'uso chiamano `storage.*` (per `is_safe_path` con `require_destructive=False`).
- Shebang spostato alla riga 1 (era alla riga 2, dopo `import re`).
- app.py: 4.233 -> 2.409 righe, 216.884 -> 109.228 byte.
- Backup: `backup/pre_fase4_1_20261223/`.

### Fase 4 - chiusura
- Snapshot zip della versione stabile: `backup/snapshot_fase4_stabile_20261223.zip` (62 file, 13,5 MB). Esclusi `backup/`, `integrato_cache/` (cache SQLite) e `__pycache__/`.
- Commit Git non eseguibile: `git` non è installato su questa macchina e `X:\AppData\service_zima` non è un repository. Lo snapshot zip fa da punto di ripristino equivalente.
- Verifica: sintassi OK e 48 test verdi (45 esistenti + 3 della UI).

### Pacchetto di distribuzione v1.4
- Creata `X:\AppData\service_zima_v1.4` come copia pulita e reinstallabile dell'app.
- Inclusi: codice (`app.py`, `storage.py`, `maintenance.py`, `czkawka_parser.py`), `templates/`, `icone/`, `tools/czkawka_cli`, dati runtime (`home_links.json`, `nightly_scan*.json`), `integrato_cache/` (database SQLite della cache hash, incluso su richiesta), `NOTE_REVISIONE.md` e `docker-compose.yml` del container attivo (`X:\.casaos\apps\custom__p2ruzgq8\`).
- Esclusi: `backup/`, `tests/`, `__pycache__/`, `.cache/`, file `*.bak`, `dir_cache.json` (cache non più usata dal codice attuale).
- Per la reinstallazione come v1.4: nel compose il bind `source: /DATA/AppData/service_zima` va portato a `/DATA/AppData/service_zima_v1.4`.
- Database SQLite ricopiato a container fermo; verifica SHA-256 OK su `service_zima_hash_cache.sqlite3` e `tools/czkawka_cli`.

### Smoke test post Fase 4
- Container riavviato e smoke test UI superato su `http://192.168.1.132:8095`.
- Verificate: pagina principale (Home con collegamenti), Stato Dischi, Duplicati, Cestini (scansione), Report (apertura).
- Fase 4 chiusa: la UI esterna (`templates/index.html`) e le rimozioni di codice morto/wrapper non hanno introdotto regressioni visibili.

### Sicurezza - password fuori dal compose (opzione A)
- Backup del compose originale: `backup/pre_compose_env_20261223/docker-compose.yml`.
- In `X:\.casaos\apps\custom__p2ruzgq8\docker-compose.yml`: `PANEL_PASS: Mina1979` -> `PANEL_PASS: ${PANEL_PASS}`.
- Nuovo file `X:\.casaos\apps\custom__p2ruzgq8\.env` (solo `PANEL_PASS=<32 caratteri casuali>`, line endings LF, permessi da restringere lato NAS).
- Il compose nel pacchetto v1.4 e' stato riallineato; aggiunto `.env.example` con il segnaposto (il `.env` reale con la password non va nel pacchetto).
- Per applicare: `docker compose up -d` dalla cartella dell'app su ZimaOS (un semplice `docker restart` non ricarica le variabili d'ambiente).
- Limite noto: CasaOS puo' rigenerare il compose se si modifica l'app dalla UI; verificare che `${PANEL_PASS}` resti.
- Resta aperto: Basic auth su HTTP in chiaro (serve TLS o reverse proxy per il trasporto).

### Sicurezza - password via `env_file` (2026-12-23)
- Backup: `backup/pre_env_file_20261223/` (compose, `.env` precedente e compose del pacchetto v1.4).
- Il `.env` e' stato spostato da `X:\.casaos\apps\custom__p2ruzgq8\.env` a `X:\AppData\service_zima\.env` (stessa cartella dell'app, quindi visibile nel container come `/app/.env`).
- In `X:\.casaos\apps\custom__p2ruzgq8\docker-compose.yml`: rimossa `PANEL_PASS: ${PANEL_PASS}` da `environment`; aggiunto `env_file: - /DATA/AppData/service_zima/.env` (percorso host corrispondente al bind `/DATA/AppData/service_zima` -> `/app`).
- Il compose del pacchetto v1.4 e' stato riallineato allo stesso `env_file`; `.env.example` contiene solo il segnaposto.
- In caso di reinstallazione sotto `/DATA/AppData/service_zima_v1.4`, aggiornare anche il percorso di `env_file`.
- Per applicare: `sudo docker compose --project-directory /DATA/.casaos/apps/custom__p2ruzgq8 up -d` (un `docker restart` non ricarica le variabili).
- Caso reale: dopo la modifica CasaOS ha rigenerato il compose, togliendo `env_file` e ripristinando `PANEL_PASS: Mina1979` in chiaro. Backup in `backup/pre_env_file_20261223/rigenerato_casaos/` e modifica ri-applicata. Dopo ogni intervento dalla UI di CasaOS va ricontrollato il compose.

### Sicurezza - soluzione definitiva: `.env` caricato dal `command` (2026-12-23)
- L'editor di CasaOS rifiuta `env_file` con l'errore `invalid user override: generated override does not reproduce submitted Compose`: la chiave non esiste nel modello della UI.
- Soluzione adottata: nessun `env_file` e nessuna `PANEL_PASS` in `environment`; il `command` termina con `set -a && . /app/.env && set +a && exec python3 /app/app.py`.
- Il segreto resta solo in `X:\AppData\service_zima\.env` (montato come `/app/.env`). Se il file manca il container va in crash-loop, quindi la presenza del file e' verificabile dal suo stato.
- `printenv PANEL_PASS` via `docker exec` risulta vuoto: e' normale, `docker exec` non eredita le variabili esportate dalla shell di avvio. Verifica corretta: `curl -u admin:<password> http://127.0.0.1:8095/` -> `200`.
- Con questa configurazione `docker restart service_zima` basta per ricaricare una password modificata nel `.env`.
- CasaOS ha ricreato l'app con un nuovo ID (`custom__jxwet7jq`); la vecchia cartella `X:\.casaos\apps\custom__p2ruzgq8` non esiste piu'. Il compose attivo non contiene la password.
- Questa modifica (separazione della password dal compose, letta da `/app/.env`) identifica la versione **1.4.1**.

### Pacchetto di backup v1.4.1 (2026-12-23)
- Creata `X:\AppData\service_zima_v1.4.1` come copia pulita dell'app: 58 file, 949.554.883 B (905,57 MiB).
- Inclusi: codice, `templates/`, `icone/` (senza `Thumbs.db`), `tools/czkawka_cli`, `integrato_cache/` (SQLite + `-wal` + `-shm`), JSON runtime, `NOTE_REVISIONE.md`, `docker-compose.yml` e `.env` con segnaposto `PANEL_PASS=cambiami123`.
- Esclusi: `backup/`, `tests/`, `__pycache__/`, `.cache/`, `*.bak`, `dir_cache.json`, `Thumbs.db`.
- Verifiche: SHA-256 di `czkawka_cli` e dei tre file SQLite identici all'originale.
- La cartella e' un backup, non una seconda installazione: il servizio resta in `/DATA/AppData/service_zima`.

### Luminosità schermo - versione 1.4.2 (2026-12-23)
- Backup pre-modifica: `backup/pre_brightness_20261223/` (app.py, templates/index.html, compose attivo e del pacchetto, NOTE_REVISIONE.md).
- `app.py`: nuove `get_backlight_status()` e `set_backlight_percent(percent)`; `/api/cpu` espone `brightness`; nuovo endpoint `POST /api/brightness_set` con body `{"percent": 0-100}`.
- La percentuale e' calcolata su `max_brightness` del device in `/sys/class/backlight/*`, quindi funziona sia sullo YogaSlim7 (max 96000) sia sul MacBookPro (max 1808).
- `templates/index.html`: slider 0-100 con pulsanti rapidi (Off, 10, 25, 50, 75, 100%) nella scheda CPU.
- Compose attivo e del pacchetto: aggiunto il bind rw `/sys/class/backlight:/sys/class/backlight` (serve per la scrittura).
- Il mount richiede una ricreazione del container (`docker compose up -d`), non un semplice restart.
- Verifica nel container: `curl -u admin:<pass> http://127.0.0.1:8095/api/cpu` deve contenere `"brightness"`; poi `curl -u admin:<pass> -X POST -H 'Content-Type: application/json' -d '{"percent":50}' http://127.0.0.1:8095/api/brightness_set` deve restituire `"ok": true`.
- UI compattata su una sola riga (label + slider + pulsanti) su richiesta dell'utente; backup `backup/pre_compact_ui_20261223/`. La UI e' letta in memoria all'avvio (`HTML_PAGE`), quindi serve `docker restart service_zima` per vederla.
- Forma finale del compose accettata dalla UI: quella canonica generata da CasaOS (long syntax per porte e volumi, `bind: create_host_path: true`, `labels`, `pull_policy: never`, memoria in byte come stringa). La UI non mostra il mount `backlight` nel suo elenco finche' non viene aggiunto li'; se si salva dalla UI senza di esso il mount viene perso, quindi va incollato il YAML completo o aggiunta la riga `+` prima di salvare.

### Pacchetto di backup v1.4.2 (2026-12-23)
- Creata `X:\AppData\service_zima_v1.4.2` con lo stesso schema della v1.4.1: 58 file, 951.384.798 B (907,31 MiB).
- Inclusi: codice, `templates/`, `icone/` (senza `Thumbs.db`), `tools/czkawka_cli`, `integrato_cache/` (SQLite + `-wal` + `-shm` allo stato attuale), JSON runtime, `NOTE_REVISIONE.md`, `docker-compose.yml` e `.env` con segnaposto `PANEL_PASS=cambiami123` (line endings LF).
- Esclusi: `backup/`, `__pycache__/`, `.cache/`, `*.bak`, `dir_cache.json`, `Thumbs.db`.
- Verifiche: SHA-256 di `czkawka_cli` e dei tre file SQLite identici all'originale.
- Il compose del pacchetto punta a `/DATA/AppData/service_zima_v1.4.2`; per ripristinare l'installazione reale va cambiato il bind in `/DATA/AppData/service_zima`.
- L'app attiva ha di nuovo un ID diverso: `custom__ebc9lcbj` (dopo l'ultimo salvataggio dalla UI). Il compose attivo contiene il mount `backlight` e il sourcing di `/app/.env`, senza `PANEL_PASS` in chiaro.
- Badge versione nella barra superiore, accanto a "Pronto": `APP_VERSION = "1.4.2"` in `app.py`, iniettato nella pagina sostituendo `__APP_VERSION__` in `templates/index.html`. Backup: `backup/pre_version_badge_20261223/`. La UI e' in memoria all'avvio: serve `docker restart service_zima`.

## Verifica multi-macchina - 2026-12-23 (solo lettura)

### Metodo
- Nessuna modifica ai file durante la verifica: confronto degli hash dei file serviti, esame della UI tab per tab (screenshot), stato delle scansioni.
- Macchine osservate: 1) ZimaOS Yoga (share `X:`, 8 core, batteria, 5 dischi); 2) 4 core, 2 dischi (`/DATA` + `SSD-Storage`); 3) 2 core, 1 disco (`/DATA`).
- Hash di riferimento: `app.py` `19718429668da8e894f03444b0cfeffcb7c9ab2781d4548ae487e88f73f3e736`, `templates/index.html` `b2fa808b27dbffe8c0594bdc85a106f436f9736166307845a76ef8b97ec50e46`. Identici sulle tre macchine (verificati anche via `docker exec` su MacBookPro e su host ZimaOS). Badge `v1.4.2` presente ovunque.

### Esito per tab
- **1 Profili CPU**: coerente; differenze solo hardware (core, batteria, GPU, power limit, governor). Macchina 3 in fallback ACPI (`Driver: acpi-cpufreq`, badge Balance senza soglie di potenza). Luminosità `0%` con slider attivo dove esiste il pannello, `N/D` con slider disabilitato sulla macchina 3 (nessun device backlight): corretto.
- **2 Prepara Script**: stessa UI e stessi default (BACKUP, categoria `backup`, ogni giorno 03:00). Elenchi dischi diversi per hardware.
- **3 Stato Dischi**: stessa UI; tutti i dischi SMART `OK`. I nomi kernel dei device non coincidono con i nomi dei mount (es. `/media/sdd` -> `/dev/sde`), ma l'I/O è mappato correttamente per mountpoint.
- **4 Report**: report diversi per macchina, nessuno in errore. Macchina 3: solo `report_DATA.txt` del 18/12 (verificare il cron locale). Macchina 1: presente il task di test `report_Origine_backup_test.txt`.
- **5 Cestini**: macchina 3 con 1,2 GB in `/DATA/.trash`, in gran parte vecchie versioni dell'app (`app_*.py`, `backup_*`, `dir_cache_*.json`, `__pycache__`). Controllare le voci nascoste (`+ 24`) prima di svuotare: operazione irreversibile.
- **7 File duplicati**: stessa UI; pianificazione notturna `01:00` attiva ovunque.

### Scansioni
- La cartella dell'app (inclusi `integrato_cache/` e `nightly_scan_history.json`) e' replicata sulle tre macchine: lo storico mostrava "5 volumi" anche dove i volumi sono 1 o 2.
- Dopo la prima scansione locale: macchina 1 -> `5/5`, macchina 3 -> `1/1` (voce "1 volumi"), macchina 2 -> scansione in corso al momento della verifica. Le voci replicate restano in coda allo storico (max 10 run) finché non escono.
- La cache hash replicata non velocizza la prima scansione: un hash viene riusato solo se percorso, device, inode, dimensione, mtime e ctime coincidono; copiando i file cambiano inode e ctime.

### Differenze non di codice
- Tab 2 "Prepara Script" vs "Backup" su un browser: personalizzazione locale in `localStorage` (`zima_tabs_cfg`), non un file dell'app.
- Riga "Dischi disponibili:" vuota dopo i due punti su tutte e tre: gia' annotata nei "Punti aperti".

### Versione 1.4.3 - azioni di spegnimento/riavvio su mobile (2026-12-23)
- Backup pre-modifica: `backup/pre_power_ui_20261223/` (`app.py`, `templates/index.html`).
- `APP_VERSION` portata a `1.4.3` (badge in barra superiore).
- Mobile (`max-width: 600px`): i pulsanti Riavvia/Spegni sono nascosti dietro il pulsante `⋯` accanto all'ingranaggio; il menu si apre/chiude con `aria-expanded`. Su desktop restano visibili come prima.
- Spegni richiede doppia conferma: dialogo di conferma + digitazione di `SPEGNI` (case-insensitive). Riavvia mantiene la sola conferma esistente.
- Richiede `docker restart service_zima` per applicare (UI letta in memoria all'avvio). Il pacchetto `service_zima_v1.4.2` resta lo snapshot della 1.4.2.

### Pacchetto di backup v1.4.3 (2026-12-23)
- Creata `X:\AppData\service_zima_v1.4.3` con lo stesso schema delle precedenti: 58 file, 952.023.590 B (907,92 MiB).
- Inclusi: codice (`APP_VERSION = "1.4.3"`), `templates/`, `icone/` (senza `Thumbs.db`), `tools/czkawka_cli`, `integrato_cache/` (SQLite + `-wal` + `-shm`), JSON runtime, `NOTE_REVISIONE.md`, `docker-compose.yml` e `.env` con segnaposto `PANEL_PASS=cambiami123` (LF).
- Esclusi: `backup/`, `__pycache__/`, `.cache/`, `*.bak`, `dir_cache.json`, `Thumbs.db`.
- Verifiche: SHA-256 di `czkawka_cli` e dei tre file SQLite identici all'originale.
- Il compose del pacchetto punta a `/DATA/AppData/service_zima_v1.4.3`; per ripristinare l'installazione reale va cambiato il bind in `/DATA/AppData/service_zima`.
- Aggiornamento delle altre macchine: copiare solo `app.py` e `templates/index.html` nella loro `/DATA/AppData/service_zima`, poi `docker restart service_zima`. Non copiare `.env` (sovrascriverebbe la password con il segnaposto) né `integrato_cache/` (cache legata ai percorsi locali).

### Versione 1.4.3.1 - SMART lento: ultima lettura valida (2026-12-23)
- Backup pre-modifica: `backup/pre_smart_stale_20261223/` (`app.py`, `templates/index.html`).
- `APP_VERSION` portata a `1.4.3.1`.
- Caso osservato: su `sde` e `sdf` (Seagate) la prima lettura da standby supera i 12 s e appariva "lettura SMART scaduta" con `N/D`; dopo "Aggiorna" rispondevano `OK`.
- `read_smart_device`: su timeout o dati illeggibili restituisce l'ultima lettura valida del disco con `stale: true`, invece di `N/D`. Cache in memoria per device (`_smart_last_good`, con lock): parte vuota a ogni avvio e si popola dopo il primo accesso riuscito.
- UI: accanto a "Utilizzo" compare `(dato vecchio)` in ambra, con tooltip esplicativo.
- Richiede `docker restart service_zima` (UI in memoria all'avvio).

### Versione 1.4.3.2 - JSON di stato in `stato/` (2026-12-24)
- Backup pre-modifica: `backup/pre_stato_folder_20261224/` (`app.py`, `NOTE_REVISIONE.md`, i 4 JSON).
- `APP_VERSION` portata a `1.4.3.2`.
- Nuova cartella `/DATA/AppData/service_zima/stato/` per `home_links.json`, `nightly_scan.json`, `nightly_scan_history.json`, `nightly_scan_state.json`.
- `app.py`: introdotta `STATE_DIR = "/DATA/AppData/service_zima/stato"`; `NIGHTLY_CONFIG`/`NIGHTLY_HISTORY`/`NIGHTLY_SCHEDULE_STATE` e `HOME_LINKS_FILE = "/app/stato/home_links.json"` puntano lì. `NIGHTLY_DIR` resta la radice dell'app per `czkawka_config`/`czkawka_cache` (nessun reset della cache pre-hash).
- Migrazione automatica all'avvio (`_migrate_legacy_state_files`): sposta i 4 JSON dalla radice a `stato/` se non già presenti; cartella creata se assente. Formato e nomi dei file invariati.
- Richiede `docker restart service_zima` (UI in memoria all'avvio); su tutte le macchine basta copiare `app.py` e `templates/index.html`.

### Pacchetto di backup v1.4.3.2 (2026-12-24)
- Creata `X:\AppData\service_zima_v1.4.3.2` con lo stesso schema delle precedenti: 58 file, 952860037 B.
- Inclusi: codice (`APP_VERSION = "1.4.3.2"`, formato data UI incluso), `templates/`, `icone/` (senza `Thumbs.db`), `tools/czkawka_cli`, `integrato_cache/` (SQLite + `-wal` + `-shm`), JSON runtime in `stato/` (`home_links.json`, `nightly_scan.json`, `nightly_scan_history.json`, `nightly_scan_state.json`), `NOTE_REVISIONE.md`, `docker-compose.yml` e `.env` con segnaposto `PANEL_PASS=cambiami123` (LF).
- Esclusi: `backup/`, `__pycache__/`, `.cache/`, `*.bak`, `dir_cache.json`, `Thumbs.db`.
- Verifiche: SHA-256 di codice, template, `czkawka_cli` e dei tre file SQLite identici all'originale; compose del pacchetto allineato a quello attivo tranne il bind `/app`.
- Il compose del pacchetto punta a `/DATA/AppData/service_zima_v1.4.3.2`; per ripristinare l'installazione reale va cambiato il bind in `/DATA/AppData/service_zima`.
- Aggiornamento delle altre macchine: copiare solo `app.py` e `templates/index.html` nella loro `/DATA/AppData/service_zima`, poi `docker restart service_zima` (la migrazione dei JSON in `stato/` è automatica all'avvio). Non copiare `.env` né `integrato_cache/`.

### Formato data UI (2026-12-24)
- Backup pre-modifica: `backup/pre_date_format_20261224/` (`templates/index.html`, `NOTE_REVISIONE.md`).
- Solo UI (`templates/index.html`): aggiunta `formatDateIt()` che converte `YYYY-MM-DD HH:MM:SS` in `DD-MM-YYYY HH:MM:SS` (e `YYYY-MM-DD` in `DD-MM-YYYY`).
- Applicata allo storico della scansione notturna ("Storico: ...") e alla riga "Ultima scansione notturna — avvio/fine" del riquadro risultati.
- Il formato salvato in `nightly_scan_history.json` e nei report resta invariato (`YYYY-MM-DD HH:MM:SS`): nessun impatto su cron/contratti.
- Richiede `docker restart service_zima` (UI in memoria all'avvio).

### UI: altezza "Utilizzo per core" e pulsanti luminosità attivi (2026-12-24)
- Backup pre-modifica: `backup/pre_core_brightness_ui_20261224/` (`templates/index.html`, `NOTE_REVISIONE.md`).
- Riquadro "Utilizzo per core": altezza fissata a 176 px (due righe da 82 px + gap 12 px), layout flex con lista a righe frazionarie (`grid-auto-rows: minmax(0, 1fr)`) e `overflow: hidden`; non sborda più rispetto ai riquadri a sinistra. Sotto 1200 px torna `height: auto`.
- Pulsanti luminosità (`Off`, `10%`, `25%`, `50%`, `75%`, `100%`): aggiunti classe `brightness-btn` e `data-brightness`; il valore corrente viene evidenziato con lo stesso stile `active-profile` dei profili energetici (bordo bianco, alone, leggero sollevamento), aggiornato da `loadCpu()` e dopo `setBrightness()`. Se la luminosità è un valore non tra i preset nessun pulsante è evidenziato.
- `APP_VERSION` resta `1.4.3.2` (solo `templates/index.html`).

### Versione 1.4.3.3 - Barra stato dinamica e selettori (2026-12-24)
- Backup pre-modifica: `backup/pre_status_busy_20261224/` (`app.py`, `templates/index.html`, `NOTE_REVISIONE.md`).
- `APP_VERSION` portata a `1.4.3.3`.
- Nuovo endpoint `GET /api/status` (`{busy, label}`): priorità a `power_state["running"]` ("Riavvio/Spegnimento"), `nightly_state["running"]` ("Scansione notturna"), `duplicate_state["running"]` ("Scansione duplicati"), altrimenti `any_report_running()` ("Backup").
- `any_report_running()`: controlla i report `.txt` con `report_status()`; usato anche in `/api/power/preflight` al posto di `backup_running = False`.
- UI: `refreshAppStatus()` con polling ogni 2 s aggiorna `#status-pill` ("Stato" + pallino colorato + etichetta breve): verde `Pronto`, blu con etichetta dell'operazione (`Scansione`, `Duplicati`, `Backup`, `Riavvio`/`Spegnimento`), rosso `Errore`. I backup Cron (esterni all'app) sono rilevati tramite stato `running` del report, quindi entro il polling.
- `_status_has_error()`: errore se `power_state["error"]` non vuoto, progress duplicati che inizia con "Errore", ultima scansione notturna in storico con `status == "error"` o almeno un report backup con stato `error`. Il rosso resta finché l'operazione successiva non riesce. `GET /api/status` restituisce anche `error`; col colore blu l'errore non viene mostrato.
- Indicatore "Stato ● ..." promosso dall'utente il 24/12 (verificato con `Stato ● Backup` blu); voce chiusa.
- Chiusura voci 24/12: tab "Stato Dischi" confermata nella versione attuale a tre schede (verificata con screenshot; il backup `pre_ui_dischi_20261222` non è presente in `backup/`); task di test `Backup Origine backup test` lasciato in pausa in `X:\AppData\cron\tasks.json` (`status: paused`, ultimo run 22/12 riuscito). Backup nota: `backup/pre_note_close_20261224/`.
- Voce titolo "ZimaOS" rimossa dai Punti aperti di `service_zima`: riguarda l'app separata `spazio_dischi` ed è già tracciata nel suo `X:\AppData\spazio_dischi\NOTE_REVISIONE.md` (sezione "Da fare"). Backup nota: `backup/pre_note_remove_spazio_20261224/`.
- Import JSON del Cron chiuso il 24/12: lo script bash generato è verificato (report Immich, Navidrome e Origine test tutti `COMPLETATO CON SUCCESSO`, task di produzione modificati a mano nell'app Cron); comportamento aggiungi/sostituisci dell'Import JSON non testato e non necessario. Backup nota: `backup/pre_note_close_cronjson_20261224/`.
- Ottimizzazione scansione Integrata chiusa il 24/12: profilo baseline su `/DATA/AppData` = 35,06 s (8.600 gruppi; `realpath` 14,65 s, walker 15,7 s, `_is_skipped` 4,15 s, SQLite ~2,3 s); test funzionale baseline in `X:\tmp\scan_test_before.txt` (2 gruppi, `results_sha256 4531ae31...037`). Scelta condivisa di non modificare il codice: la scansione è già accettabile (~35 s, notturna ~6 min) e i rischi non giustificano il guadagno. Lo script di verifica resta in `X:\tmp\scan_test_check.py`. Backup nota: `backup/pre_note_close_scanopt_20261224/`.
- Rifiniture etichette: backup `backup/pre_status_label_20261224/` e `backup/pre_status_short_20261224/` (`app.py`, `templates/index.html`, `NOTE_REVISIONE.md`). `power_state["action"]` registra `reboot`/`poweroff` per mostrare l'etichetta giusta; etichette accorciate: `Scansione` (notturna), `Duplicati`, `Backup`, `Riavvio`/`Spegnimento`.
- Tab "Prepara Script" (scelta A): i 4 selettori mostrano `Scegli un disco o una cartella...` al posto di `Dischi disponibili:` vuoto.
- Voci 5 e 6 rimosse dai "Punti aperti".
- Richiede `docker restart service_zima` (UI in memoria all'avvio).

### Versione 1.4.3.4 - Script Cron in background contro il timeout di 2 minuti (2026-12-25)
- Backup pre-modifica: `backup/pre_cron_detach_20261224/` (`app.py`, `templates/index.html`, `NOTE_REVISIONE.md`).
- `APP_VERSION` portata a `1.4.3.4`.
- Causa: il Cron di ZimaOS termina ogni task dopo 2 minuti (`timeout after 2m0s`). Il 24/12 `Backup AppData` (primo backup completo) e' stato ucciso al 68% (7,37 GiB copiati); il 14/12 era gia' successo a Immich. I backup brevi/incrementali non toccano il limite.
- `build_cron_command()`: il comando generato ora avvia il lavoro in una nuova sessione con `setsid bash -c '...' </dev/null >/dev/null 2>&1 &`; il Cron ritorna subito e rsync prosegue in background.
- Aggiunto lock atomico per task (`ln -s "$$" /tmp/zima_backup_<hash12>.lock`): se il processo e' ancora attivo la nuova esecuzione esce senza avviare un secondo rsync; un lock rimasto da un processo morto viene recuperato automaticamente. `trap` rimuove il lock all'uscita.
- L'esito reale resta nel report (`INIZIO BACKUP/SINCRONIZZA/SPOSTA`, `.progress`, `ESITO: ...`) letto in **4. Report** e dallo stato dell'app; il Cron segnera' il task completato all'avvio.
- `report_status()`: riconosce come "in corso" anche `INIZIO SINCRONIZZA` e `INIZIO SPOSTA` (prima solo `INIZIO BACKUP`).
- UI Prepara Script: nota aggiornata (avvio in background, esito reale nel report).
- Verifiche: `py_compile` OK; test di generazione per backup/sync/move in `X:\tmp\test_cron_v1434.py` (struttura comando, lock distinti, percorsi, quoting `shlex`, roundtrip); test `report_status()` su report finti.
- Richiede `docker restart service_zima`; poi rigenerare lo script da **2. Prepara Script** e sostituirlo in Cron -> Edit.
- Test in produzione: task `Backup AppData` (id `de9d41fa0aad51ae`, `0 3 * * *`) rigenerato dalla UI con il nuovo comando; il 24/12 alle 11:34:54 (comando manuale) e il 25/12 alle 03:03:00 (schedulato) il backup e' arrivato a `ESITO: COMPLETATO CON SUCCESSO` (`total size is 53.25G`, 9,69G trasferiti in ~3 minuti; nessun timeout).

### Pacchetto di backup v1.4.3.4 (2026-12-25)
- Creata `X:\AppData\service_zima_v1.4.3.4` con lo stesso schema delle precedenti: 58 file, 956.318.766 B (912,02 MiB).
- Inclusi: codice (`APP_VERSION = "1.4.3.4"`), `templates/`, `icone/` (senza `Thumbs.db`), `tools/czkawka_cli`, `integrato_cache/` (SQLite + `-wal` + `-shm`), JSON runtime in `stato/`, `NOTE_REVISIONE.md`, `docker-compose.yml` e `.env` con segnaposto `PANEL_PASS=cambiami123` (LF).
- Esclusi: `backup/`, `tests/`, `__pycache__/`, `.cache/`, `*.bak`, `dir_cache.json`, `Thumbs.db`.
- Verifiche: SHA-256 di codice, template, `czkawka_cli`, SQLite (inclusi `-shm` e `-wal`) e JSON identici all'originale; compose del pacchetto con bind `/DATA/AppData/service_zima_v1.4.3.4` e senza `PANEL_PASS`.
- Il compose del pacchetto punta a `/DATA/AppData/service_zima_v1.4.3.4`; per ripristinare l'installazione reale va cambiato il bind in `/DATA/AppData/service_zima`.
- Aggiornamento delle altre macchine: copiare solo `app.py` e `templates/index.html` nella loro `/DATA/AppData/service_zima`, poi `docker restart service_zima`. Non copiare `.env` ne' `integrato_cache/`.

### Aggiornamento punti aperti (2026-12-25)
- Backup nota: `backup/pre_note_punti_20261225/NOTE_REVISIONE.md`.
- Sezione "Punti aperti" aggiornata: rimossi i punti chiusi (password/PANEL_PASS, Fase 3/4, pianificazione backup con Cron, `backup/pre_revisione_20261221`, `import re` prima dello shebang); aggiunti i punti emersi dalla verifica del 25/12 (pulizia, compose obsoleto nel progetto, `report_pulizia_docker.txt` assente, task Cron vecchi).
- Chiuso il discorso password: `PANEL_PASS` vive solo in `X:\AppData\service_zima\.env`, caricato dal `command` del compose; nessuna occorrenza nel compose attivo.
- NOTE aggiornata allineata in `service_zima_v1.4.3`, `service_zima_v1.4.3.2`, `service_zima_v1.4.3.4` (solo NOTE; codice invariato).

### Verifica Cron "Pulizia settimanale Docker" (2026-12-25)
- Backup nota: `backup/pre_note_pulizia_docker_20261225/NOTE_REVISIONE.md`.
- Task `Pulizia settimanale Docker` (id `2da54f1826a9935a`, `0 4 * * 0`, status `running`): prossimo run 27/12/2026 04:00; ultimo run 25/12/2026 10:48:47 (manuale, 428 ms, `completed`).
- Log `X:\AppData\cron\logs\2da54f1826a9935a.json`: 9 esecuzioni, tutte `completed` (86-444 ms), sempre `Total reclaimed space: 0B`.
- Report `\\ZIMAOSYOGA\Usb_1Tb\Backup\Report\report_pulizia_docker.txt` presente (198 B, 25/12 10:48:47): `INIZIO PULIZIA DOCKER`, `Total reclaimed space: 0B`, `Total: 0B`, `ESITO: COMPLETATO CON SUCCESSO`.
- Il file risultava assente nella verifica delle 10:40; e' stato creato dal run manuale delle 10:48:47. Voce rimossa dai punti aperti e spostata tra le voci chiuse.
- Da verificare il run schedulato di domenica 27/12 04:00 (scrittura report e nuovo esito).

### Consolidamento archivio versioni e backup (2026-12-25)
- Backup nota pre-modifica: `backup/pre_archivio_20261225/NOTE_REVISIONE.md` (poi spostato in `X:\AppData\service_zima_archivio\backup\pre_archivio_20261225\`).
- Creato `X:\AppData\service_zima_archivio\`: riferimento pulito `v1.4.3.4\` (senza `integrato_cache\`), `versioni\` e `backup\` con i soli file diversi o unici, `MANIFEST_SHA256.txt` locale per ogni snapshot e globale, `INDICE_REVISIONI.md`.
- Regola di deduplica: i file identici a `v1.4.3.4` o gia' presenti in un altro snapshot sono rimandi nel manifest (`RIMANDO -> percorso`), non copie fisiche. Esclusi da tutti gli snapshot: `integrato_cache\` (SQLite + WAL + SHM), `__pycache__\`, `.cache\`, `Thumbs.db`, `*.bak`, `dir_cache.json`; il binario `tools\czkawka_cli` e' tenuto una sola volta in `v1.4.3.4\`.
- Rimosse dopo verifica hash: 8 cartelle in `X:\AppData\` (`service_zima_file_base_V1`, `service_zima_v1.0.1`, `service_zima_v1.4`, `service_zima_v1.4.1`, `service_zima_v1.4.2`, `service_zima_v1.4.3`, `service_zima_v1.4.3.2`, `service_zima_v1.4.3.4`) e `X:\AppData\service_zima\backup\` (20 cartelle: 19 preesistenti + `pre_archivio_20261225`). L'installazione attiva `X:\AppData\service_zima` non e' stata toccata.
- Numeri: prima 513 file / 6.797.867.492 B (6.482,95 MiB); in archivio 118 file di dati per circa 41,4 MB (manifest e indice esclusi); risparmio 6.756.494.066 B (6.443,49 MiB, 99,39%) al netto di manifest, indice e aggiornamento della NOTE.
- `NOTE_REVISIONE.md`: aggiornata solo in `service_zima` e in `service_zima_archivio\v1.4.3.4`; gli snapshot storici di `versioni\` conservano la NOTE originale dell'epoca; l'originale del 25/12 e' in `backup\pre_archivio_20261225`.

### Versione 1.4.4 - Telemetria Docker nella Home (2026-12-25)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_docker_bar_20261225\` (`app.py`, `templates/index.html`, `docker-compose.yml`, `NOTE_REVISIONE.md`, `.env`).
- `APP_VERSION` portata a `1.4.4`.
- Home: nuova sezione `#home-dk` sopra la griglia a 5 colonne: fascia riepilogativa con 5 metriche e barre sottili (RUN attivi/totali; HEALTH healthy/healthcheck; WUD aggiornamenti disponibili; RAM container in GiB; CPU container in %) e griglia compatta dei soli container attivi con pallino di stato, badge `UPD`, CPU %, RAM in MiB e micro-barra CPU. Aggiornamento automatico ogni 10 s; un container avviato compare al giro successivo.
- Backend: `get_container_status()` esteso con dettaglio per-container (`id`, `name`, `state`, `health`, `has_healthcheck`, `cpu_percent`, `memory_bytes`), riepilogo `health` e `host_memory_bytes`; cache Docker ridotta da 25 s a 8 s. Health ricavato dal campo `Status` di Docker (`healthy`, `unhealthy`, `health: starting`); HEALTH = healthy/healthcheck, con avviso per unhealthy/restarting.
- WUD: nuovo `get_wud_status()` con Basic Auth, timeout 3 s, cache 60 s e fail-open; matching per ID container (fallback sul nome); nuovo endpoint `GET /api/home/docker` che combina Docker e WUD. Credenziali spostate in `X:\AppData\service_zima\.env` (`WUD_URL`, `WUD_USER`, `WUD_PASS`), non nel compose ne' nel template; `/api/containers` resta compatibile per la tab CPU.
- Compose attivo invariato (`X:\.casaos\apps\custom__ebc9lcbj\docker-compose.yml`); `X:\AppData\service_zima\docker-compose.yml` non modificato (obsoleto).
- Verifiche: `py_compile` OK; test parser health e test mock di `get_home_docker_telemetry()` OK; WUD HTTP 200 (29 container, 8 aggiornamenti); test UI headless con DOM renderizzato (RUN 3/5, HEALTH 1/2, WUD 2, RAM 0.3 GiB, CPU 7.5%, card e badge UPD); nessun errore JS.
- Richiede `docker restart service_zima` per caricare `app.py`, template e `.env`; dopo il riavvio verificare `/api/home/docker` e i badge UPD nella Home.

### Backend telemetria Docker: quota CPU per container e web_url (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_cpu_quota_web_url_20261226\` (`app.py`, `NOTE_REVISIONE.md`).
- `app.py`, `get_container_status()` / `_fetch_container_status_uncached()`: per ogni container attivo il payload espone `cpu_percent` relativo alla quota assegnata, `cpu_quota` (core) e `has_cpu_limit`. La quota viene ricavata da `HostConfig` tramite Docker inspect (`NanoCpus` → `CpuQuota`/`CpuPeriod` → `CpusetCpus` → core logici host) e memorizzata in `_DOCKER_CONTAINER_META_CACHE`, aggiornata solo quando cambia la firma lista/stato dei container (id + state).
- `cpu_percent` per container = `(cpu_cores / cpu_quota) * 100`, dove `cpu_cores` e' la metrica Docker stats convertita in core usati (`100%` Docker = 1 core). Il riepilogo generale `cpu_percent` resta invariato (somma delle percentuali raw dei container).
- `web_url`: nuovo campo per container, ricavato dalla mappatura `stato/home_links.json` (match per nome normalizzato o porta esplicita) oppure dalla porta TCP pubblicata (`http://<IP_HOST>:<PORTA>`, IP LAN piu' frequente nei collegamenti Home, fallback gateway Docker); per container host-network senza mappatura usa `Config.ExposedPorts`. `web_url: null` per container backend-only (`immich-postgres`, `immich-redis`, `immich-machine-learning`, `beszel-agent`, `linkwarden-meilisearch`, `linkwarden-postgres` e suffissi db/agent).
- Frontend non modificato in questa fase. Verifiche: `py_compile` OK; test isolati con mock Docker (`C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_cpu_quota.py`) su precedenza quota, cpuset, cache inspect, payload, `web_url` e blocklist backend: 4 test OK.
- Richiede `docker restart service_zima` per rendere attive le modifiche.

### Frontend Home: card Docker cliccabili, quota CPU, nodi ZimaOS e link compatti (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_ui_20261226\` (`templates/index.html`, `stato/home_links.json`, `NOTE_REVISIONE.md`). Backend `app.py` non modificato.
- Card Docker: se `web_url` e' un URL http/https valido la card diventa `<a target="_blank" rel="noopener noreferrer">` con classe `is-clickable`, icona esterna discreta e hover con bordo azzurro; con `web_url: null` resta un `div` non cliccabile senza hover.
- Badge quota CPU: accanto a `CPU <percentuale>` appare `(Nc)` formattato come intero o con 1 decimale (es. `(3c)`, `(8c)`, `(1.5c)`); se `has_cpu_limit == true` il badge e' azzurro tenue, altrimenti grigio neutro.
- Colonna ZimaOS Server: `stato/home_links.json` ridotto a 3 voci (Yoga 7, Macbookpro, MacMini); il frontend genera per ogni nodo il pulsante `>_ SSH` su `http://<host>:7681/` con `event.stopPropagation()`. Il corpo della card apre l'interfaccia web del nodo; in modifica restano i pulsanti di gestione.
- Card link in basso: rimossa la riga visibile dell'URL/IP; restano icona e nome centrati verticalmente, URL completo solo nel `title` al passaggio del mouse.
- Verifiche: JSON `home_links.json` valido; rendering headless Chrome della Home con dati mock (3 card server + 3 SSH, 5 card Docker con `a`/`div` coerenti, badge quota `(1.5c)`, `(3c)`, `(8c)`, nessun URL visibile nelle card, 0 errori di parsing JS); screenshot ispezionato.
- Possibili duplicati tra card Docker cliccabili in alto e link in basso: colonna Docker -> Dockhand, Arcane, Sonarr, WUD (NextExplorer non trovato tra i container dei compose esaminati); colonna Varie -> Linkwarden, Navidrome, Memos (HomeAssistant no, host diverso).
- Richiede `docker restart service_zima` (o ricarica della pagina) per servire il template e `home_links.json` aggiornati.

### Home Docker autonoma da home_links.json: griglia 5 colonne con icone (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_docker_autonomy_20261226\` (`app.py`, `templates/index.html`, `NOTE_REVISIONE.md`).
- `app.py`, `_fetch_container_status_uncached()` / helper Docker: rimossa ogni lettura di `home_links.json` nel calcolo dei container. `web_url` deriva solo dalle porte TCP pubblicate da Docker (`http://<IP_LAN>:<PORTA>`) oppure da `Config.ExposedPorts` per `network_mode: host`; restano `web_url: null` per i backend (`immich-postgres`, `immich-redis`, `immich-machine-learning`, `beszel-agent`, `linkwarden-meilisearch`, `linkwarden-postgres` e suffissi backend, aggiunto `-db`).
- `IP_LAN`: nuovo `_get_container_host_ip()` che legge route e indirizzi locali dal network namespace host (`/proc/1/net/route`, `/proc/1/net/fib_trie`, resi disponibili da `pid: host`), sceglie l'IPv4 privato della rete del gateway e usa `_get_docker_host_ip()` come fallback. Nessuna dipendenza da file di configurazione o URL esterni.
- `icon_url`: nuovo campo per container, valorizzato solo se `web_url` e' presente. Slug Dashboard Icons da nome container in lowercase, `_` -> `-`, rimozione prefissi comuni (`big-bear-`, `custom-`, `org-icewhale-`, `icewhale-`) e suffissi (`-server`, `-app`, `-web`); URL `https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/<slug>.png` (es. `immich-server` -> `immich`, `big-bear-dockhand` -> `dockhand`, `big-bear-beszel` -> `beszel`). `icon_url: null` se `web_url` e' null.
- `templates/index.html`, sezione Docker: griglia a 5 colonne su desktop (`repeat(5, minmax(0, 1fr))`), fallback 3 colonne <=1450 px, 2 colonne <=900 px, 1 colonna <=560 px. Ordinamento: prima le app cliccabili (`web_url` valido) in ordine alfabetico, poi i backend (`web_url: null`) in ordine alfabetico.
- Card Docker: padding e gap aumentati, icona 32x32 a sinistra; per le app carica `icon_url` con fallback SVG container su `onerror`; per i backend icona SVG database grigia e opacita' ridotta (0.76), card non cliccabile. A destra: riga superiore con pallino, nome (senza troncamento forzato, va a capo se serve), badge `UPD` e freccia esterna; riga inferiore con CPU, badge quota e RAM; micro-barra CPU mantenuta. La sezione inferiore dei collegamenti non e' stata modificata.
- Verifiche: `py_compile` OK; 4 test unitari con mock Docker (`C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_home_docker_autonomy.py`) su slug/icon_url, payload autonomo da `home_links.json`, blocklist backend e IP LAN: OK; rendering headless Chrome con 7 container mock: 5 colonne a 1600 px, 3 a 1366 px, 2 a 800 px, 1 a 500 px, ordinamento app/backend corretto, fallback `onerror` attivo, dropdown `home-grid` inferiore invariato rispetto al backup, nessun errore JS; screenshot ispezionati.
- Richiede `docker restart service_zima` per caricare `app.py` e il template aggiornati.

### Home: icone locali, spazio_dischi cliccabile, ZimaOS Server su 3 colonne (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_ritocchi_finali_20261226\` (`app.py`, `templates/index.html`, `stato/home_links.json`, `NOTE_REVISIONE.md`).
- Nuova cartella `X:\AppData\service_zima\stato\icons\` (nel container `/app/stato/icons/`) con 6 icone PNG scaricate e verificate (firma PNG, dimensioni e byte):
  - `lan-orangutan.png` (61840 B) da `https://cdn.jsdelivr.net/gh/selfhst/icons/png/lan-orangutan.png`;
  - `pi-hole.png` (22642 B) da `https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons/png/pi-hole.png`;
  - `wud.png` (88947 B) da `https://cdn.jsdelivr.net/gh/selfhst/icons/png/wud.png`;
  - `memos.png` (221398 B) da `https://cdn.jsdelivr.net/gh/selfhst/icons/png/memos.png`;
  - `mie-spese.png` (17883 B) da `http://192.168.1.132:5050/icon/budget-board.png`;
  - `service-zima.png` (21420 B) da `https://cdn-icons-png.flaticon.com/512/2906/2906274.png`.
- `app.py`, endpoint locale: aggiunto `GET /api/home/icon/<filename>` (non era presente nel file; aggiunto ora) che serve solo file con estensione immagine da `HOME_ICON_DIR` = `<cartella app>/stato/icons/` con controllo `realpath` anti-traversal e `Cache-Control: public, max-age=86400`; `/icone/<filename>` per i collegamenti resta invariato.
- `app.py`, override icone: nuova mappa prioritaria `_LOCAL_CONTAINER_ICON_OVERRIDES` + helper `_get_local_container_icon_filename(name)`. `_build_container_icon_url(name, web_url)` ora restituisce `/api/home/icon/<file>` per `lan-orangutan`, `pihole`/`pi-hole`, `wud`, `memos`, `mie-spese`, `service_zima`; per `spazio_dischi` usa `/api/home/icon/zimaos.png` se il file esiste in `stato/icons/`, altrimenti `/api/home/icon/service-zima.png` (`zimaos.png` non e' presente in `stato/icons/`, quindi al momento viene usata `service-zima.png`; basta copiare `zimaos.png` nella cartella per farlo preferire automaticamente). Gli altri container continuano con l'icona Dashboard Icons; i backend restano `icon_url: null`.
- `app.py`, `spazio_dischi`: non era in `_BACKEND_ONLY_CONTAINERS`; il problema era `network_mode: host` senza `Config.ExposedPorts`, quindi `web_url` risultava null. Aggiunta la mappa `_HOST_NETWORK_WEB_PORT_FALLBACKS = {"spazio-dischi": 8190}` usata solo per container host-network senza porte esposte (porta Flask di `spazio_dischi` da compose, `PORT` default 8190). Ora `web_url` = `http://<IP_LAN>:8190` e la card e' cliccabile tra le app.
- `app.py`, `DEFAULT_HOME_GROUPS` ridotto a `["ZimaOS Server"]` (usato solo se `home_links.json` manca o non e' valido).
- `templates/index.html`, card Docker: nuovo helper `getHomeDkIconUrl()` che accetta URL `http(s)` e percorsi locali sicuri `/api/home/icon/<filename>`; rimossa `decoding="async"` dalle icone Docker per il rendering immediato (evita icone vuote nei frame iniziali/screenshot).
- `templates/index.html`, sezione inferiore: `.home-grid` e `.home-group-items` a 3 colonne uguali su desktop (`grid-template-columns: repeat(3, minmax(0, 1fr))`), fallback 2 colonne <=900 px e 1 colonna <=560 px. `renderHomeGrid()` avvolge le voci in `.home-group-items`: le 3 card (Yoga 7, Macbookpro, MacMini) sono affiancate in una riga, ciascuna con icona, nome e pulsante `>_ SSH` (`http://<host>:7681/`) integrato a destra. I gruppi restano a piena larghezza (`grid-column: 1 / -1`).
- `stato/home_links.json`: mantenuto solo il gruppo `ZimaOS Server` con i 3 nodi (Yoga 7, Macbookpro, MacMini); rimossi i gruppi Docker, Router / Web, Utility e Varie (backup nel percorso sopra).
- Verifiche: `py_compile` OK; 4 test esistenti + 7 nuovi test (`C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_home_ritocchi_finali.py`) OK su override icone, fallback zimaos/service-zima, `web_url` host-network di `spazio_dischi`, payload Docker, endpoint `/api/home/icon/` (200 PNG e 404 su file mancanti/traversal/estensioni non immagine), contenuto `home_links.json`, presenza e validita' dei 6 PNG. Rendering headless Chrome con server locale che serve template e icone: 3 colonne a 1600 px (stessa riga, larghezze uguali, 3 pulsanti SSH a destra, nomi Yoga 7/Macbookpro/MacMini), 2 colonne a 850 px, 1 colonna a 500 px; griglia Docker a 5 colonne; 7 immagini locali caricate senza fallback; `spazio_dischi` renderizzato come `<a href="http://192.168.1.132:8190">` cliccabile e ordinato tra le app; icona di sezione inferiore caricata; screenshot ispezionato.
- Richiede `docker restart service_zima` per caricare `app.py` e il template; dopo il riavvio verificare `GET /api/home/docker` (icon_url locali e `web_url` di `spazio_dischi`) e la Home.

### Home: rifiniture visive KPI, allineamento ZimaOS Server e versione v1.4.5 (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_rifiniture_visive_20261226\` (`app.py`, `templates/index.html`, `NOTE_REVISIONE.md`). `stato/home_links.json` non modificato in questo passaggio.
- `templates/index.html`, allineamento colonne Docker: `.home-dk-summary` (RUN, HEALTH, WUD, RAM, CPU) passato da `repeat(auto-fit, minmax(120px, 1fr))` + gap 8 px a `repeat(5, minmax(0, 1fr))` + gap 12 px, identico a `.home-dk-cards` (`repeat(5, minmax(0, 1fr))`, gap 12 px). Anche il margine superiore di `.home-dk-cards` e' 12 px. Media query allineate per entrambe le griglie: 3 colonne <=1450 px, 2 <=900 px, 1 <=560 px.
- `templates/index.html`, KPI separati dalle card: `.home-dk-metric` con sfondo piu' luminoso `#1b2a44` (pannello `#0b1220`, card `#0f172a`), bordo `rgba(148, 163, 184, 0.38)` (card `0.16`), padding `9px 11px`, `border-radius: 9px` e leggero `box-shadow` interno superiore.
- `templates/index.html`, sezione ZimaOS Server: `.home-grid` ora e' un pannello analogo a `.home-dk` (stesso bordo `1px solid rgba(148, 163, 184, 0.22)`, stesso padding `11px 12px 12px`, stesso `border-radius: 11px`, sfondo `#0b1220`, nessun margine laterale) cosi' i bordi interni combaciano al pixel con la griglia Docker. Titolo `.home-group h2` ridotto da `1.1rem` a `0.95rem` (15.2 px), margine inferiore 10 px, padding 0.
- `app.py`: `APP_VERSION` aggiornato da `"1.4.4"` a `"1.4.5"`; il template lo mostra nell'header tramite `__APP_VERSION__` (`v1.4.5`).
- Verifiche: `py_compile` OK; test esistenti 4/4 e 7/7 OK; rendering headless Chrome a 1600 px (`C:\Users\WDO\AppData\Local\Temp\opencode\render_home_rifiniture_test.py`): 5 box KPI e 5 colonne card con `left`/`right`/larghezza identici (delta 0.00 px), gap orizzontali 12 px e gap verticale 12 px, pannelli `.home-grid` e `.home-dk` con stessi bordi esterni, prima card server allineata a sinistra della prima card Docker e ultima card server allineata a destra della quinta card Docker, 3 card server sulla stessa riga, titolo `15.2px`, sfondo KPI piu' luminoso di card e pannello, header `v1.4.5`; fallback responsive 3/2/1 colonne verificato a 1400/850/500 px; screenshot ispezionato. Verificato anche il rendering delle icone locali e degli SSH (test precedente ancora OK).
- Richiede `docker restart service_zima` per caricare `app.py` (versione) e il template aggiornati.

### Home: compattazione verticale per singola schermata 1920x1080 (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_compattazione_20261226\` (`templates/index.html`, `NOTE_REVISIONE.md`). `app.py` non modificato.
- `templates/index.html`, solo CSS:
  - `body`: padding verticale da `20px` a `16px` (laterale invariato `20px`); `.home-dk` margine inferiore da `18px` a `12px`; `.home-grid` margine/pannello invariato come struttura.
  - `.home-dk` e `.home-grid`: padding verticale da `11px/12px` a `9px` (laterale `12px` invariato); cosi' i due pannelli restano allineati al pixel.
  - `.home-dk-metric`: padding da `9px 11px` a `7px 11px`; `.home-dk-value` `margin-top` da `2px` a `1px`; `.home-dk-sub` `margin-top` da `1px` a `0`; `.home-dk-bar` `margin-top` da `6px` a `4px`.
  - `.home-dk-cards`: `column-gap: 12px` (identico ai KPI) e `row-gap: 8px` (era `gap: 12px`), `margin-top` da `12px` a `10px`.
  - `.home-dk-card`: padding da `10px 12px 9px` a `8px 10px`.
  - `.home-group h2`: margine inferiore da `10px` a `7px` (font `0.95rem` invariato).
  - `.home-node-main`: padding verticale da `7px` a `6px`; `.home-group-items .home-node-card` `min-height: 44px`.
- Verifiche: test esistenti 4/4 e 7/7 OK; rendering headless Chrome con 28 container mock (`C:\Users\WDO\AppData\Local\Temp\opencode\measure_home_height.py`): `bodyScrollHeight` da 779 px a 700 px (-79 px), bordo inferiore contenuto da 759,2 px a 684,2 px (-75 px); a 1920x1080 e 1920x950 `overflow=0`; larghezze KPI e card ancora identiche (5 colonne, `alignCols=true`), pannelli `.home-dk`/`.home-grid` allineati, prima/ultima card server allineate alle colonne Docker, 3 card server su una riga; screenshot 1920x1080 ispezionato. `app.py` non toccato (hash/mtime invariati).

### Home: titolo ZimaOS Server nascosto fuori modifica e card Docker piu' ariose (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_bilanciamento_20261226\` (`templates/index.html`, `NOTE_REVISIONE.md`). `app.py` non modificato (hash `8914F37AD8C3` invariato).
- `templates/index.html`, solo CSS (nessuna modifica JS):
  - nuova regola `.home-grid:not(.home-editing) .home-group h2 { display: none !important; }`: il titolo `ZimaOS Server` non viene mostrato fuori dalla modalita' modifica (la classe `home-editing` e' aggiunta dal JS esistente su `.home-grid`); in modifica l'`<h2>` torna visibile con i pulsanti di gestione del gruppo. Il pannello `.home-grid` mantiene `padding: 9px 12px`, quindi sopra e sotto le 3 card server restano 9 px + 1 px di bordo (offset misurati 10 px / 10 px).
  - `.home-dk-cards`: `row-gap` da `8px` a `11px`, `column-gap: 12px` invariato (allineato ai 5 KPI).
  - `.home-dk-card`: padding da `8px 10px` a `10px 12px`.
- Verifiche: test esistenti 4/4 e 7/7 OK; rendering headless Chrome con 28 container mock (`C:\Users\WDO\AppData\Local\Temp\opencode\measure_home_bilanciamento.py`) pre/post: `bodyScrollHeight` 700 px -> 713 px, `overflow=0` a 1920x1080 e 1920x950; fuori modifica `h2 display=none` (non visibile), in modifica `display=flex` visibile con testo `ZimaOS Server`; padding pannello `9px 12px`, offset verticale card server 10 px sopra e 10 px sotto; card Docker `padding=10px 12px`, `rowGap=11`, `colGap=12`; KPI e card ancora su 5 colonne allineate al pixel, pannelli `.home-dk`/`.home-grid` allineati, 3 card server su una riga; screenshot 1920x1080 ispezionato.
- Richiede `docker restart service_zima` per caricare il template aggiornato.

### Home Docker: fix calcolo cpu_percent per container con campioni in memoria (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_cpu_percent_fix_20261226\` (`app.py`, `NOTE_REVISIONE.md`).
- Causa: `get_one_container_stats()` chiamava `/containers/{id}/stats?stream=false&one-shot=true` e calcolava il delta solo da `cpu_stats - precpu_stats` della stessa risposta. Con `stream=false`/`one-shot=true` Docker Engine puo' restituire `precpu_stats` vuoto, azzerato o uguale a `cpu_stats`, quindi `cpu_delta`/`system_delta` risultavano 0 e il container mostrava 0.0%/0.1% anche sotto carico.
- `app.py`, `get_one_container_stats()` e helper:
  - nuovi `_DOCKER_CPU_SAMPLE_LOCK`, `_DOCKER_CPU_SAMPLES` (per `container_id`: `total_usage`, `system_cpu_usage`, `monotonic_ts`), `_DOCKER_CPU_MICRO_READ_DELAY = 0.2` e helper `_stats_uint()`, `_extract_container_cpu_sample()`, `_extract_precpu_sample()`, `_fetch_container_stats_raw()`.
  - a ogni polling salva il campione corrente in memoria (sotto lock) e usa il campione precedente dello stesso `container_id` per calcolare `cpu_delta = curr_total - prev_total` e `system_delta = curr_system - prev_system`; i campioni con contatori azzerati/regrediti (riavvio container) vengono scartati.
  - al primissimo giro (nessun campione in memoria) usa `precpu_stats` solo se realmente popolato e cresciuto; se vuoto/zerato/uguale a `cpu_stats` esegue una micro-lettura ravvicinata (attesa 0.2 s e seconda chiamata stats) e aggiorna il campione con la seconda lettura.
  - `cpu_cores = (cpu_delta / system_delta) * online_cpus`; il valore `cpu_percent` restituito da `get_one_container_stats()` resta `cpu_cores * 100` (compatibilita').
- `app.py`, `_fetch_container_status_uncached()`:
  - pruning dei campioni CPU dei container non piu' attivi.
  - `cpu_percent` per container = `min(100.0, max(0.0, (cpu_cores / cpu_quota) * 100.0))`, quindi percentuale relativa alla quota assegnata (`cpu_quota` da inspect, fallback core host).
  - riepilogo generale `docker.cpu_percent` = `sum((cpu_cores / host_cpus) * 100.0)` riferito all'intero host (prima sommava `cpu_cores * 100` senza normalizzare per i core host).
- Verifiche: `py_compile` OK. Nuovo test multi-campione `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_cpu_percent.py` (5/5 OK): due polling con `precpu_stats` vuoto e contatori avanzati (micro-lettura al primo giro, cache al secondo) -> container quota 2.0 con 1.0 core = 50.0%, quota 1.0 con 1.0 core = 100.0%, over-quota 3.0 core su quota 2.0 = 100.0% (clamp), senza limite 2.0 core su host 8 = 25.0%, idle = 0.0%, riepilogo host 87.5%; `precpu_stats` popolato usa il fallback senza micro-lettura; `precpu_stats == cpu_stats` attiva la micro-lettura; primo campione senza delta si recupera al polling successivo; pruning dei campioni dei container rimossi. Test esistenti aggiornati e verdi: `test_service_zima_home_docker_autonomy.py` 4/4 (fixture con `precpu_stats` valido e attesa riepilogo host-relative) e `test_service_zima_home_ritocchi_finali.py` 7/7.
- Richiede `docker restart service_zima` per caricare `app.py`; dopo il riavvio verificare `GET /api/home/docker` sotto carico (percentuali per container rispetto alla quota e riepilogo host).

### Profili CPU: controllo termico automatico e versione v1.4.6 (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_thermal_policy_v146_20261226\` (`app.py`, `index.html`, `NOTE_REVISIONE.md`).
- `app.py`:
  - `APP_VERSION = "1.4.6"`; l'header della dashboard usa il placeholder `v__APP_VERSION__` in `templates/index.html` e mostra `v1.4.6`.
  - aggiunta `collect_thermal_snapshot()` (assente nella versione precedente): legge i sensori hwmon con chiave `<chip>_<label>` normalizzata (`coretemp_package_id_0` da coretemp/Package id 0, `nvme_sensor_2` da nvme/Sensor 2) e converte i millidegrees in °C. `get_thermal_package_temp()` usa esclusivamente `coretemp_package_id_0` e ignora i sensori NVMe. `get_cpu_status()` mostra come `temp` il package CPU (fallback alla logica precedente solo se il sensore package manca) e aggiunge `thermal`.
  - nuovo regolatore termico: `THERMAL_POLICY_FILE = stato/thermal_policy.json`; default `enabled: false`, soglie °C `warm_enter 58`, `warm_exit 54`, `hot_enter 70`, `hot_exit 64` (isteresi 4°C e 6°C, minimo validato 4°C), profili `cool: balance`, `warm: balance`, `hot: eco`; profili ammessi `eco/balance/performance`; scrittura atomica e `last_change` persistito.
  - macchina a stati: Fascia 1 Fresco (< 58°C) -> profilo preferito `cool`; Fascia 2 Carico sostenuto (>= 58°C, rientro < 54°C) -> `warm` (default Bilanciato/`balance_power`); Fascia 3 Protezione termica (>= 70°C, rientro < 64°C) -> `hot` (default Eco/Powersave con Turbo OFF; `no_turbo=1`, EPP `power`). Da Fascia 3 con temperatura sotto 54°C rientra direttamente in Fascia 1.
  - `thermal_controller_loop()` in thread daemon avviato in `__main__`, tick ogni `THERMAL_POLL_INTERVAL = 15 s`, attivo solo con `enabled`; `thermal_controller_tick()` / `_thermal_evaluate_locked()` applicano il profilo tramite `set_cpu_profile()`; se il package sensor manca registra `last_error` e non agisce (nessun fallback su altri sensori); riallineamento automatico se il profilo attivo non coincide con quello della fascia.
  - API: `POST /api/thermal_policy` salva/valida `enabled`, `thresholds`, `profiles` e se abilita valuta subito; `GET /api/cpu` include `thermal` (badge `AUTO TERMICO: ATTIVO (39.0°C -> Bilanciato)` oppure `AUTO TERMICO: MANUALE`, soglie, profili, fascia, `last_change`, `last_error`, `sensor_available`); `POST /api/cpu_set` con profilo valido mette in pausa AUTO TERMICO (`pause_thermal_auto_for_manual()`) prima di applicare e restituisce `auto_paused: true`.
- `templates/index.html`:
  - nuovo pannello "Regolatore Termico Automatico" nella scheda 1 con badge stato, checkbox Modalità Automatica Termica, 3 fasce con soglie Ingresso/Rientro °C e profili selezionabili, pulsante Salva politica termica e ultimo cambio automatico; griglia 3 colonne (1 colonna sotto 900px).
  - `loadCpu()` chiama `renderThermal(d.thermal)` senza sovrascrivere i campi mentre l'utente li modifica (`thermalFormDirty`); `applyCpu()` con AUTO TERMICO attivo chiede conferma, invia `manual: true` e gestisce `auto_paused`.
- `stato/thermal_policy.json`: creata la configurazione di default (AUTO TERMICO disattivato) con soglie e profili di default.
- Verifiche: `py_compile` OK. Nuovo test `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_thermal_policy.py` (6/6 OK): snapshot hwmon con `coretemp_package_id_0` e `nvme_sensor_2` (NVMe ignorato; package assente -> nessuna azione); transizioni con isteresi (57.9 -> 1, 58.0 -> 2, 54.0 resta 2, 53.9 -> 1, 70.0 -> 3 applica eco, 64.0 resta 3, 63.9 -> 2 applica balance, 53.9 -> 1); profilo preferito personalizzato `performance` applicato all'attivazione; validazione (isteresi < 4°C rifiutata, profilo non valido rifiutato, ingresso Protezione <= Carico rifiutato); sensore package assente non usa NVMe; pausa automatica su scelta manuale e riattivazione; endpoint HTTP `/api/thermal_policy`, `/api/cpu`, `/api/cpu_set` con `auto_paused`. Test esistenti verdi: `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4, `test_service_zima_home_ritocchi_finali.py` 7/7. Rendering headless Chrome (`C:\Users\WDO\AppData\Local\Temp\opencode\render_cpu_thermal_test.py`, 1920x1080, mock): header `v1.4.6`, griglia termica 3 colonne, badge `AUTO TERMICO: ATTIVO (45.0°C -> Bilanciato)` / `AUTO TERMICO: MANUALE`, campi soglie/profili popolati, conferma su clic manuale con `manual: true`, salvataggio soglie con payload corretto, screenshot ispezionato (`C:\Users\WDO\AppData\Local\Temp\opencode\cpu_thermal_tab.png`).
- Richiede `docker restart service_zima` per caricare backend, template e thread regolatore; dopo il riavvio verificare `GET /api/cpu` (`thermal.sensor_available`, `temp` package ~39-55°C e nessuna azione automatica finché AUTO TERMICO è disattivato).

### Home: micro-barra CPU sulle card Docker (2026-12-26)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_cpu_edge_bar_20261226\` (`index.html`, `NOTE_REVISIONE.md`).
- `templates/index.html`:
  - `.home-dk-card` resa `position: relative; overflow: hidden` e aggiunto pseudo-elemento `::after` (2px, `left: 0; bottom: 0; width: var(--cpu-bar, 0%)`, `pointer-events: none`, `transition: width 0.35s ease, background 0.18s`), colore di default bianco tenue `rgba(226, 232, 240, 0.55)`;
  - classe `.cpu-edge-hot::after` con `background: #ef4444` per `cpu_percent >= 90`;
  - in `renderHomeDockerCards()` calcolati `barPct` (clamp 0-100), `cpuHotClass` (`cpu-edge-hot` se `cpu >= 90`) e stile inline `--cpu-bar: <pct>%` sulla card (container senza dato o a 0% -> barra 0px, colore bianco tenue);
  - nessuna modifica a padding/altezza delle card: la barra è sovrapposta all'interno del bordo inferiore.
- Verifiche: nuovo script headless `C:\Users\WDO\AppData\Local\Temp\opencode\measure_home_cpu_edge_bar.py` (Chrome 1920x1080, mock container): card 0% -> barra 0px bianca; 25% -> 87.0px bianca; 89.9% -> 313.0px bianca; 90.0% -> 313.3px rossa (`#ef4444`); 150% -> clamp 100% (348.1px) rossa; senza dato -> 0px bianca; altezza card invariata (62.06px). Riconfronto `measure_home_bilanciamento.py` prima/dopo: `scrollH=928`, `bodyScrollH=713`, `dkH=556.17`, `gridH=64`, `rowGap=11`, `colGap=12`, 5 colonne, nessuna variazione di layout ne' overflow orizzontale. Test esistenti dopo la modifica: `test_service_zima_thermal_policy.py` 6/6, `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4; `test_service_zima_home_ritocchi_finali.py` 6/7 (unico FAIL `test_home_links_solo_zimaos_server`: lo stato live `home_links.json` contiene in piu' `Cron`, `HomeAssistant`, `Dashboardicons`, variazione esterna al template non correlata alla micro-barra).
- Richiede `docker restart service_zima` per servire il template aggiornato (stesso riavvio necessario per la v1.4.6).

### Regolatore termico: polling 3 s e fallback CPU multi-piattaforma (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_thermal_poll3_fallback_20261227\` (`app.py`, `index.html`, `NOTE_REVISIONE.md`, `test_service_zima_thermal_policy.py`).
- `app.py`:
  - `THERMAL_POLL_INTERVAL` ridotto da `15.0` a `3.0` secondi (thread `thermal_controller_loop`, tick ogni 3 s quando AUTO TERMICO è attivo).
  - nuovo fallback CPU in `get_thermal_package_temp()` / `_thermal_resolve_cpu_temp()`: usa `coretemp_package_id_0` se presente; altrimenti, in ordine, `thermal_zone*` (priorità `x86_pkg_temp` > `acpitz` > `cpu`/`soc` > altre zone, solo con temperatura valida) e media dei sensori hwmon CPU (`coretemp`, `k10temp`, `zenpower`, `cpu_thermal`, `acpitz`, `soc_thermal`) dello snapshot. Sensori/chip NVMe, `drivetemp`, SATA/SCSI/USB/MMC, `sd*` ed etichette `composite`/disco sono sempre esclusi.
  - nuova `collect_thermal_zones()` per leggere `/sys/class/thermal/thermal_zone*` (type + temp in millidegree -> °C), usata dal fallback.
  - `get_cpu_status()` ora usa lo stesso resolver per `temp`, eliminando la doppia logica di fallback (la temperatura mostrata da `GET /api/cpu` e quella usata dal regolatore coincidono); rimosso il blocco duplicato su thermal_zone*/hwmon.
  - `get_thermal_status()` espone `sensor` (id reale: `coretemp_package_id_0`, `k10temp_tctl`, `acpitz`, `cpu_hwmon_avg`, ...) e il nuovo `sensor_source` (`package` / `fallback_thermal_zone` / `fallback_hwmon` / `null`); `sensor_available` vero anche con fallback. `last_error` aggiornato: `Sensore coretemp_package_id_0 non disponibile e nessun fallback CPU utilizzabile.` se manca qualsiasi sensore CPU (solo NVMe -> ancora nessuna azione).
- `templates/index.html`: tooltip del toggle aggiornato a "Controlla ogni 3 s la temperatura CPU (coretemp_package_id_0 o sensore CPU di fallback, esclusi NVMe/disco)".
- Verifiche: `py_compile` OK. `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_thermal_policy.py` aggiornato e verde (10/10): intervallo `3.0` e loop con `wait(3.0)` due volte + 1 tick; tooltip a "ogni 3 s" e assenza di "ogni 15 s"; fallback `k10temp_tctl` con NVMe a 77°C ignorato, `GET /api/cpu` mostra `62.0 C`, controller in Fascia 2; fallback thermal_zone con priorità `x86_pkg_temp` > `acpitz`, zona NVMe esclusa, nodo acpi-cpufreq a 47.5°C -> `GET /api/cpu` `47.5 C` e Fascia 1; media sensori hwmon CPU (`cpu_hwmon_avg` 59.0°C); solo NVMe -> nessun fallback e `last_error`; tutti i test precedenti (isteresi 58/54/70/64, validazione, pausa manuale, endpoint HTTP). Test esistenti: `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4; `test_service_zima_home_ritocchi_finali.py` 6/7 (stesso FAIL noto `test_home_links_solo_zimaos_server` per voci extra in `home_links.json` live).
- Richiede `docker restart service_zima` per caricare il nuovo intervallo, il fallback e il tooltip.

### RAM netta Docker e pulsante SSH opzionale sui collegamenti Home (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_docker_mem_ssh_links_20261227\` (`app.py`, `index.html`, `NOTE_REVISIONE.md`, `test_service_zima_home_ritocchi_finali.py`).
- `app.py`, calcolo RAM container:
  - nuovo helper `_compute_container_memory_bytes(memory_stats)`: usa `max(0, usage - stats.inactive_file)` se `inactive_file` è presente (cgroup v2 / kernel moderni / ZimaOS), altrimenti `max(0, usage - stats.cache)` se presente `cache` (cgroup v1), altrimenti `usage`; valori mancanti/non validi trattati come 0 e risultato mai sotto zero.
  - `get_one_container_stats()` ora usa l'helper: il valore netto (Page Cache esclusa, come `docker stats`) alimenta `memory_bytes` di ogni container, il totale `RAM` (`memory_bytes`), il riepilogo Home (`container / host`) e il riquadro `Più memoria` (`top_memory_bytes` / `top_name`) sia in `/api/containers` sia in `/api/home/docker`.
- `app.py`, collegamenti Home (`home_links.json` / `/api/home-links`):
  - `_normalize_home_groups()` salva e restituisce per ogni voce `ssh_enabled` (bool) e `ssh_target` (stringa, vuota = host dell'URL sulla porta 7681).
  - retrocompatibilità: se `ssh_enabled` è assente, viene considerato `True` per i record con target/comando SSH già configurato (`ssh_target`/`ssh_url`/`ssh_command`) o per i nodi server del gruppo `ZimaOS Server` (URL radice su host LAN/localhost); `False` per i semplici link HTTP/HTTPS (Cron, HomeAssistant, Dashboardicons). Un `ssh_enabled` esplicito ha sempre priorità.
- `templates/index.html`:
  - modale collegamento: checkbox `Mostra pulsante SSH` (`hm-ssh-enabled`) e campo `hm-ssh-target` mostrato/nascosto da `updateHmSshFields()`; salvataggio di `ssh_enabled` e `ssh_target`.
  - rendering: il pulsante `>_ SSH` e lo stile nodo compaiono solo se `it.ssh_enabled === true`; `buildServerSshUrl(url, sshTarget)` usa il target esplicito (host:porta o URL http/https) oppure il fallback `http://<hostname>:7681/`; rimosso il vincolo che mostrava SSH a tutte le voci del gruppo ZimaOS Server.
  - etichette/tooltip RAM coerenti tra Home e Profili CPU & Sistema: `RAM`/`RAM attiva`, tooltip "RAM attiva dei container (Page Cache esclusa, come docker stats)", card con "RAM attiva (Page Cache esclusa)", formato `GiB`/`MiB` allineato.
- Verifiche: `py_compile` OK. Nuovo test `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_docker_memory.py` (7/7 OK): RAM netta cgroup v2 (`inactive_file`), cgroup v1 (`cache`), fallback `usage`, clamp a 0, valori non validi/None; payload completo `_fetch_container_status_uncached()` con netto su ogni container, totale e top memoria; retrocompatibilità `ssh_enabled` su record legacy (nodi server True, Cron/HomeAssistant/Dashboardicons False, target legacy True, flag esplicito prioritario); POST/lettura `/api/home-links` con persistenza e iniezione `__HOME_INIT__`; marker template checkbox/tooltip. Aggiornato `test_service_zima_home_ritocchi_finali.py` (7/7 OK, incluso lo storico FAIL `test_home_links_solo_zimaos_server` allineato ai link web presenti in `home_links.json`). Test esistenti verdi: `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4, `test_service_zima_thermal_policy.py` 10/10. `test_service_zima_cpu_quota.py` resta obsoleto e fallisce già prima delle modifiche (usa funzioni rimosse `_read_home_link_entries` e vecchia semantica `cpu_percent`).
- Richiede `docker restart service_zima` per caricare `app.py` e il template; dopo il riavvio verificare in Home che la RAM dei container scenda verso il valore di `docker stats`, che il riquadro RAM di Profili CPU & Sistema riporti lo stesso netto e che `>_ SSH` compaia solo sui nodi abilitati.

### Profili 24H nella barra termica e versione v1.4.7 (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_thermal_history_24h_v147_20261227\` (`app.py`, `index.html`, `NOTE_REVISIONE.md`, `test_service_zima_thermal_policy.py`).
- `app.py`:
  - `APP_VERSION = "1.4.7"`; il badge in `templates/index.html` (`v__APP_VERSION__`) mostra `v1.4.7`.
  - nuove costanti/strutture storico: `THERMAL_HISTORY_FILE = stato/storico_profili_cpu.log`, `THERMAL_HISTORY_WINDOW_SEC = 24*3600`, categorie `performance`/`balanced`/`eco`, etichette (`Performance`, `Bilanciato`, `Eco / Protezione`), mappa profili (`performance` -> `performance`; `balance_power`/`balanced`/`balance` -> `balanced`; `power`/`powersave`/`eco` -> `eco`).
  - `parse_thermal_history(path=None)`: legge il log `YYYY-MM-DD HH:MM:SS | <old> -> <new> | Temp: <T>`, ignora righe non valide/profili sconosciuti, normalizza suffissi `(Turbo:ON/OFF)` e `Avvio`, estrae timestamp, profili/categorie e temperatura; eventi ordinati per timestamp. `_thermal_history_clean_profile()`, `_thermal_profile_category()`, `_thermal_history_log_profile()`.
  - `_append_thermal_history_event()`: aggiunge subito una riga nel log (stesso formato dello script cron) a ogni cambio automatico del regolatore termico interno; chiamato in `_thermal_apply_locked()` quando `profile_changed` (protetto da `_THERMAL_HISTORY_LOCK`), cosi' la timeline si aggiorna in tempo reale ogni 3 s senza attendere il cron da 5 min.
  - `get_thermal_history_24h(now=None, path=None, current_profile=None)`: costruisce i segmenti proporzionali sulla finestra `now-24h..now`; stato iniziale = ultimo evento noto prima delle 24h, altrimenti `from_category` del primo evento in finestra, altrimenti profilo attivo corrente; cambi tra categorie uguali non contati; percentuali `pct_performance`/`pct_balanced`/`pct_eco` arrotondate a 1 decimale e riequilibrate per sommare 100.0; ogni segmento include `category`, `label`, `start_ts`/`end_ts`, `start_label`/`end_label`, `start_full`/`end_full`, `duration_sec`, `width_pct`, `temp`, `pct`; `switches_24h` = cambi di categoria nella finestra; fallback su `last_change` di `thermal_policy.json` se l'evento interno non e' ancora nel log.
  - nuova rotta `GET /api/thermal/history-24h` (JSON, senza cache).
- `templates/index.html`:
  - nella riga `.thermal-actions` del pannello termico, a destra di "Ultimo cambio automatico", nuovo widget `.thermal-history#thermal-history-24h`: barra orizzontale `24px` arrotondata (`7px`) con segmenti colorati (`performance #10b981`, `balanced #f59e0b`, `eco #ef4444`), riferimenti orari `-24h`, `-18h`, `-12h`, `-6h`, `Ora`; tooltip per segmento con profilo, fascia `inizio – fine` (con data se a cavallo di giornata), durata (`Xh YYm`) e temperatura del cambio; a destra riepilogo su due righe `PROFILI 24H • <N> cambi` e legenda pallini `Perf: XX%`, `Bil: XX%`, `Eco: XX%`.
  - `renderThermalHistory(data)` / `loadThermalHistory()`: polling ogni 3 s (`thermalHistoryTimer`) solo quando la scheda Profili CPU & Sistema e' attiva, azzerato in `showTab()`; stato vuoto grigio se nessun segmento.
  - layout responsive: sotto `1100px` il widget va a capo a piena larghezza con grafico sopra e riepilogo sotto; invariata la griglia termica a 1 colonna sotto `900px`.
- Verifiche: `py_compile` OK. `test_service_zima_thermal_policy.py` esteso e verde (15/15): parsing log e append evento, percentuali 25/25/50 con somma 100.0 e cambi fra categorie uguali ignorati, segmenti/etichette/temperature, nessun cambio nelle 24h -> 100% profilo attivo, cambio del regolatore interno registrato subito nel log ed esposto da `GET /api/thermal/history-24h`, marker versione/widget/polling 3 s. Test esistenti verdi: `test_service_zima_docker_memory.py` 7/7, `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4, `test_service_zima_home_ritocchi_finali.py` 7/7. Verifica su log reale (`stato/storico_profili_cpu.log`, 77 eventi): 75 cambi, 76 segmenti, percentuali 82.6% Perf / 13.2% Bil / 4.2% Eco, somma 100.0. Smoke test headless Chrome (`C:\Users\WDO\AppData\Local\Temp\opencode\smoke_thermal_24h.py`, mock): badge `v1.4.7`, titolo `PROFILI 24H • 2 cambi`, percentuali 25/25/50, tacche `-24h/-18h/-12h/-6h/Ora`, segmenti 25/25/50% con colori e tooltip `Performance · 10:00 – 16:00 · 6h 00m · 46.0°C`, barra alta `24px`, nessun overflow orizzontale a 1920x1080; a 1000x900 widget a capo (altezza 62px) senza overflow.
- Richiede `docker restart service_zima` per caricare `app.py` e il template; dopo il riavvio verificare in Profili CPU & Sistema che il widget mostri i 24h dal log reale e si aggiorni entro 3 s dopo un cambio automatico.

### Profili 24H: rifinitura grafica barra inferiore (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_thermal_24h_ui_refine_20261227\` (`templates/index.html`, `NOTE_REVISIONE.md`, `test_service_zima_thermal_policy.py`).
- `templates/index.html` (solo CSS, markup della riga inferiore e rendering di `renderThermal`/`renderThermalHistory`):
  - rimossa la riga tacche `.thermal-history-ticks` (`-24h`, `-18h`, `-12h`, `-6h`, `Ora`); la barra `.thermal-history-chart` ora contiene solo `.thermal-history-bar` ed e' centrata verticalmente nella riga (`align-items:center`).
  - colori segmenti e pallini legenda allineati ai pulsanti di "PROFILO ENERGETICO": `performance #f59e0b` (ambra), `balanced #3b82f6` (blu), `eco #10b981` (verde smeraldo); aggiornati sia le classi CSS `.thermal-history-seg.cat-*` / `.th-dot.cat-*` sia la costante JS `THERMAL_HISTORY_COLORS`.
  - "Ultimo cambio automatico" su due righe compatte e centrate verticalmente tra il pulsante `Salva politica termica` e la barra: `#thermal-last-main` = `Ultimo cambio automatico: <at_label>` e `#thermal-last-detail` = `<TEMP>°C • <from> -> <to> (<profilo>)` (es. `47.0°C • Fascia 2 -> Fascia 1 (Performance)`); gestiti attivazione senza `from_band` e temperatura assente; rimossa la vecchia struttura `.thermal-actions-left`.
  - `.thermal-history` con `flex:1 1 360px` e `.thermal-history-chart` senza `max-width` per occupare lo spazio centrale; `.thermal-history-seg` con `min-width:2px`; `.thermal-history-summary` con `margin-right:12px`, allineamento a destra su desktop e reset a `0`/left sotto `1100px`; testi stato con `white-space:normal` sotto `1100px`.
- Test: aggiornati i marker in `test_service_zima_thermal_policy.py` (nuovi colori CSS/JS, due righe `thermal-last-main`/`thermal-last-detail`, `min-width:2px`, `margin-right:12px`; assenza di tacche e `.thermal-actions-left`). Copia aggiornata salvata anche in `X:\AppData\service_zima\test_service_zima_thermal_policy.py` (hash identico alla copia in `C:\Users\WDO\AppData\Local\Temp\opencode\`).
- Verifiche: `py_compile` OK. Suite verdi: `test_service_zima_thermal_policy.py` 15/15, `test_service_zima_docker_memory.py` 7/7, `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4, `test_service_zima_home_ritocchi_finali.py` 7/7. Smoke test headless Chrome (`C:\Users\WDO\AppData\Local\Temp\opencode\smoke_thermal_24h.py`, mock): nessuna tacca, `Ultimo cambio automatico: 27/12/2026 12:47:36` + `47.0°C • Fascia 2 -> Fascia 1 (Performance)`, segmenti `rgb(245,158,11)`/`rgb(59,130,246)`/`rgb(16,185,129)` al 25/25/50%, barra `24px` larga `1082px` a 1920x1080 con centro verticale allineato al testo (`barCenterDelta=0`), `margin-right` riepilogo `12px`, nessun overflow; a 1000x900 wrap senza overflow. Screenshot ispezionato (`C:\Users\WDO\AppData\Local\Temp\opencode\thermal_24h_refine.png`).
- Richiede `docker restart service_zima` per servire il template aggiornato.

### File duplicati: pannello risultati chiaro durante scansione, stop ed errori (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_dup_ui_clarity_20261227\` (`templates/index.html`, `NOTE_REVISIONE.md`).
- `templates/index.html`, scheda "7. File duplicati" (solo frontend; `app.py` non modificato):
  - nuovo box `#duplicates-scan-state` (`.dup-state`, nascosto con `hidden`) con icona animata/colorata, titolo, griglia `Fase attiva` / `Cartella analizzata` / `File elaborati` e nota "I risultati completi compariranno qui al termine dell'analisi."; stili dedicati per gli stati `running` (bordo e spinner blu), `cancelled` (ambra) ed `error` (rosso), griglia a 1 colonna sotto `900px`.
  - stato `running` (scansione attiva, inclusa scansione notturna): `setDuplicateInfoState("running", data)` nasconde completamente `#duplicates-results` (classe `idle`, contenuto svuotato) e svuota `#duplicates-actions`, quindi spariscono riepilogo con contatori a zero, "Nessun file identico trovato..." e pulsanti `Sposta tutto in quarantena`/`Elimina tutto`. Il box mostra in tempo reale: fase attiva dal campo `progress`, cartella ricavata da `path_a`/`path_b`/`scope` e dal testo (`Prima cartella`, `Seconda cartella`, `Cartella selezionata`, altrimenti entrambe), conteggio file elaborato da `describeDuplicateProgressCount()` (`individuati N file`, `calcolati X di Y file`, `Verifica SHA-256 su N file` / `X di Y file`, `Conteggio completato`, fallback su `files_a`/`files_b` solo se > 0, altrimenti `—`).
  - durante le azioni di spostamento/eliminazione (`progress` `Verifica e spostamento/eliminazione: ...`, rilevate da `isDuplicateActionRunning()`) il riepilogo con i gruppi resta visibile e si aggiorna solo la barra di stato, evitando di mostrare "Scansione in corso..." per una gestione file.
  - stati `stopped`/`cancelled` (`progress` `Scansione interrotta...`/`Interruzione...`) e `error` (`progress` `Errore...`): `duplicateProgressState()` riconosce l'esito; il box mostra rispettivamente "Scansione interrotta manualmente" con spiegazione dei risultati parziali scartati oppure "Scansione non riuscita" con il dettaglio dell'errore; griglia contatori e risultati finali restano nascosti e i pulsanti azione assenti.
  - stato `completed`: il box informativo viene nascosto (`hideDuplicateInfoState()`), tornano visibili `#duplicates-results` con il riepilogo completo dei numeri reali, l'elenco dei gruppi e i pulsanti d'azione (`Sposta tutto in quarantena`, `Elimina tutto`, `Sposta in quarantena`, `Elimina`) sia per "Confronta due cartelle" sia per "Cerca duplicati in una cartella". Rimossa la vecchia scritta intermedia "Preparazione scansione..." nel terminale all'avvio.
  - `startDuplicateScan()` mostra subito il box "Scansione in corso..." con `Fase attiva: Avvio confronto` e le cartelle selezionate dopo l'ok di `/api/duplicates/start`, poi avvia il polling.
- Test: nuovo `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_dup_ui.py` (2/2 OK: marker markup/CSS del box, helper di stato/parsing, gestione running/cancelled/error/completed, assenza della vecchia scritta "Preparazione scansione..."); copia aggiornata salvata anche in `X:\AppData\service_zima\test_service_zima_dup_ui.py` (hash identico).
- Verifiche: `py_compile` OK. Suite verdi: `test_service_zima_dup_ui.py` 2/2, `test_service_zima_thermal_policy.py` 15/15, `test_service_zima_docker_memory.py` 7/7, `test_service_zima_cpu_percent.py` 5/5, `test_service_zima_home_docker_autonomy.py` 4/4, `test_service_zima_home_ritocchi_finali.py` 7/7. Smoke test headless Chrome (`C:\Users\WDO\AppData\Local\Temp\opencode\smoke_dup_ui.py`, mock): durante `running` (inventario `Prima cartella: individuati 1234 file`, hash `Seconda cartella: calcolati 12 di 40 file candidati`, `Cartella selezionata: individuati 777 file`) il box è visibile con titolo `Scansione in corso...`, fase/cartella/conteggio aggiornati e nota corretta, risultati e pulsanti nascosti, nessun "File presenti: 0"/"File con copia identica: 0"/"Nessun file identico trovato"; in `cancelled` titolo `Scansione interrotta manualmente` e griglia nascosta; in `error` titolo `Scansione non riuscita` e dettaglio `disco non disponibile`; in `completed` (compare e single, con e senza gruppi) box nascosto, risultati visibili con numeri reali e pulsanti azione presenti solo con gruppi.
- Richiede `docker restart service_zima` per servire il template aggiornato.

### Home: gruppi Docker "Applicazioni principali" / "Servizi di supporto" e cestini standard (2026-12-27)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_home_groups_trash_20261227\` (`app.py`, `templates/index.html`, `storage.py`, `maintenance.py`, `NOTE_REVISIONE.md`). `APP_VERSION` resta `1.4.7`.
- **Intervento 1 - Gruppi Docker Home (`app.py`, `templates/index.html`):**
  - `app.py`: nuovo file override `stato/docker_groups.json` (`DOCKER_GROUPS_FILE = os.path.join(STATE_DIR, "docker_groups.json")`), caricato da `load_docker_group_overrides()` (chiavi nomi container in minuscolo, valori ammessi `main`/`support`, voci non valide ignorate) e salvato in modo atomico da `save_docker_group_override(name, group)`; `group="auto"` rimuove l'override e riporta il container alla regola automatica. Nuovi endpoint `GET /api/home/docker/group` (`{"ok": true, "groups": {...}}`) e `POST /api/home/docker/group` (payload `{"name": "<container>", "group": "main" | "support" | "auto"}`, validazione nome/gruppo ed errori JSON `{"ok": false, "error": ...}`).
  - `classify_home_docker_group(name, icon_url, overrides)`: priorita' all'override manuale; altrimenti `"support"` se manca `icon_url` (nessuna icona personalizzata) oppure se il nome (lowercase) termina con `-postgres`, `-redis`, `-meilisearch`, `-machine-learning`, `-agent`, `-db`, `-worker`; tutti gli altri `"main"`.
  - `get_home_docker_telemetry()` aggiunge il campo `ui_group` a ciascun container attivo del payload `/api/home/docker` (filtro `running` invariato, `/api/containers` non modificato); gli override sono riletti a ogni chiamata, quindi il cambio gruppo e' visibile subito anche con la cache stat container di 8 s.
  - `templates/index.html` (Home): sopra la griglia `#home-dk-cards` nuova intestazione `#home-dk-main-head` `APPLICAZIONI PRINCIPALI (<N>)` con le card `ui_group == "main"`. Sotto, sotto-riquadro `#home-dk-support` (`.home-dk-support`, bordo sottile, sfondo dedicato) con pulsante `#home-dk-support-toggle` richiudibile tramite freccia `▾`/`▸` (aperto di default, stato `homeDkSupportCollapsed = false` mantenuto tra i refresh da 10 s), titolo `SERVIZI DI SUPPORTO / INFRASTRUTTURA (<M>)` e griglia `#home-dk-support-cards`; se `M == 0` l'intero sotto-riquadro e' nascosto (`hidden`). Aggiunto `getHomeDkUiGroup(c)` con fallback alla stessa regola automatica se `ui_group` manca.
  - Ogni card (sia principali sia supporto) ha il piccolo pulsante `.home-dk-move` (`↓` per spostare in Supporto, `↑` per riportare in Principali, `title`/`aria-label` espliciti) accanto a badge `UPD`/icona esterna: `moveHomeDockerGroup(ev, btn)` chiama `POST /api/home/docker/group` con `{name, group}` e ricarica i dati; `preventDefault`/`stopPropagation` evitano l'apertura del link della card. Stile compatto invariato (CPU, RAM, barra CPU, badge `UPD`); stato Docker non disponibile ora nasconde anche il sotto-riquadro e azzera l'intestazione principale.
- **Intervento 2 - Cestini standard (`storage.py`, `maintenance.py`, `templates/index.html`):**
  - `storage.py`: `get_dynamic_trash_paths()` scansiona le voci di primo livello dei volumi locali/USB attivi (`allow_destructive`) e di `/DATA/.media/<nome>` per i mount `/media/*`, riconoscendo `.trash`, `.Trash`, `.Trash-*` (es. `.Trash-0`, `.Trash-1000`), `.recycle`, `.Trashes` e `$RECYCLE.BIN` (confronto case-insensitive). Deduplica sempre per `(st_dev, st_ino)` (bind mount `/DATA` vs `/DATA/.media/...`) ed esclude i percorsi con segmenti `.service_zima-quarantine`/`quarantena_duplicati` o prefissi cloud FUSE `onedrive_*`/`dropbox_*` (`_is_excluded_trash_path()`).
  - `maintenance.py`: `scan_trash()` ignora i file di sistema `desktop.ini`, `Thumbs.db`, `ehthumbs.db`, `.DS_Store` (conteggio `system_files` a parte) e le sottocartelle vuote; ogni voce ora include `empty` (`true` se nessun file reale e nessun errore di lettura) e le `entries` mostrate escludono i file di sistema. Un cestino con soli `desktop.ini`/cartelle vuote risulta `0` file, `0 B`, `empty: true`.
  - `maintenance.py`: `empty_trash()` forza i permessi prima e durante la rimozione (`_make_writable()` con `chmod`, `_prepare_removal()` su tutto l'albero, `onerror` `_rmtree_onerror` con retry dopo `chmod` di path e cartella padre; retry anche su `os.remove`), utile per file/cartelle read-only di `$RECYCLE.BIN`/Samba. Il risultato mantiene `ok`/`removed`/`emptied`/`errors` e aggiunge `details: [{"path", "removed", "errors"}]` con gli errori residui per singolo cestino.
  - `templates/index.html` (scheda "5. Cestini"): titolo aggiornato a `.trash, .Trash-*, $RECYCLE.BIN`; `scanTrash(cardErrors)` marca le card vuote con `Cestino vuoto (solo file di sistema o cartelle vuote)` (niente elenco voci per i vuoti) e mostra gli errori residui di svuotamento per singola card (`.trash-item.has-error`, `.trash-error`) tramite `trashCardErrors` popolato da `details` in `emptyTrash()`; il riepilogo testuale degli errori resta anche in `#trash-out`.
- Test: nuovi `C:\Users\WDO\AppData\Local\Temp\opencode\test_service_zima_docker_groups.py` (6/6 OK: classificazione automatica main/support e suffissi, override manuale + reset `auto`, validazione/file malformato, `ui_group` in `/api/home/docker` senza toccare `/api/containers`, endpoint HTTP GET/POST `/api/home/docker/group`, marker template Home) e `test_service_zima_trash_cleanup.py` (9/9 OK: rilevamento `.trash`/`.Trash-*`/`.recycle`/`.Trashes`/`$RECYCLE.BIN`, esclusione quarantena e cloud FUSE, deduplica per inode, cestino con soli file di sistema marcato vuoto, svuotamento file/cartelle read-only, errori residui per singola card, svuotamento mirato, marker template Cestini); copie salvate anche in `X:\AppData\service_zima\test_service_zima_docker_groups.py` e `test_service_zima_trash_cleanup.py` (hash identici).
- Verifiche: `py_compile` OK su `app.py`, `storage.py`, `maintenance.py`. Suite verdi: `docker_groups` 6/6, `trash_cleanup` 9/9, `dup_ui` 2/2, `thermal_policy` 15/15, `docker_memory` 7/7, `cpu_percent` 5/5, `home_docker_autonomy` 4/4, `home_ritocchi_finali` 7/7. Smoke test headless Chrome (`C:\Users\WDO\AppData\Local\Temp\opencode\smoke_home_groups_trash.py`, mock): Home con 2 principali e 3 supporto -> intestazioni `APPLICAZIONI PRINCIPALI (2)` e `SERVIZI DI SUPPORTO / INFRASTRUTTURA (3)`, sotto-riquadro visibile con bordo `1px` e sfondo dedicato, freccia `▾`, 5 pulsanti di spostamento con target corretti, badge `UPD` conservato; collasso -> griglia nascosta e freccia `▸` (stato mantenuto dopo nuovo rendering), riapertura OK; click su `plex` -> chiamata `{"name": "plex", "group": "support"}` con `preventDefault`/`stopPropagation`; senza container di supporto il sotto-riquadro resta `hidden`; lista vuota -> `Nessun container attivo`. Cestini: card `$RECYCLE.BIN` vuota con testo `Cestino vuoto (solo file di sistema o cartelle vuote)` e classe `empty`; dopo `emptyTrash()` con errore residuo su `.Trash-0` la card mostra `.has-error` e `Errori svuotamento: ...` mentre le altre restano senza errori.
- Richiede `docker restart service_zima` per caricare `app.py`, `storage.py`, `maintenance.py` e il template aggiornato.

### Versione v1.4.8 - Profili CPU calibrati, backup configurabile e crediti chicohaager (2026-12-28)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_thermal_profiles_20261228\` (profil termici) e `X:\AppData\service_zima_archivio\backup\pre_release_v148_20261228\` (`app.py`, `README.md`, `NOTE_REVISIONE.md`, `templates/index.html`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.4.8"`; il badge `v__APP_VERSION__` mostra `v1.4.8`.
- **Profili CPU e regolatore termico (testati su Intel Core i5-1135G7):**
  - `CPU_PROFILES` aggiornati con `max_perf_pct` e label esatte: `performance` (`no_turbo=0`, `max_perf_pct=80`, EPP `performance`, PL1/PL2 25W/35W, `Turbo 80% · 25W / 35W`), `balance` (`no_turbo=0`, `max_perf_pct=70`, EPP `balance_power`, 15W/25W, `Turbo 70% · 15W / 25W`), `eco` (`max_perf_pct=100` prima di `no_turbo=1`, EPP `power`, 10W/15W, `Turbo OFF · 10W / 15W`). `max_perf_pct` scritto sempre prima di `no_turbo`.
  - Nuovo `DEFAULT_THERMAL_POLICY` (`cool_profile=performance`, `warm_enter=78.0`/`warm_exit=65.0` -> `balance`, `hot_enter=85.0`/`hot_exit=72.0` -> `eco`) e `THERMAL_DEFAULT_POLICY` derivato. Anti-flapping: cambio fascia immediato; riallineamento nella stessa fascia solo dopo `THERMAL_REALIGN_COOLDOWN = 20.0` s da `last_apply_ts` (`changed=False`, `cooldown_skipped=True`, nessuna scrittura in storico/`last_change`).
  - Template: etichette watt/turbo, select termici, `PROFILE_META`, descrizioni fasce e fallback `cool` -> `performance`. `stato/thermal_policy.json` di produzione non modificato.
- **Crediti e link a chicohaager (`templates/index.html`, `README.md`):** nel Tab 2 ("Prepara Script") riferimento discreto all'app Cron (`https://github.com/chicohaager/cron`, `target="_blank" rel="noopener"`); nel Tab 6 Card 1 link a ZimaOS Module Manager (`https://github.com/chicohaager/zimaos-module-manager`), Card 2 titolo `2. ZVM-Extra (chicohaager)` e link a `https://github.com/chicohaager/ZVM-Extra`; in `README.md` sezione "Licenza e crediti" voce dedicata a Holger Kuehn (`chicohaager`) con i tre link.
- **Percorso backup configurabile nel Tab 6 / Card 3 (`app.py`, `templates/index.html`):** rimossi `Usb_1Tb/Backup` fisso dalla descrizione e `/DATA/Backup` dalla creazione cartelle. Nuovi helper `get_default_backup_path()` (primo volume `external` in `/media` da `storage.discover_volumes()` + `/Backup`, fallback `/media/Backup`), `normalize_setup_backup_path()` (accetta percorsi assoluti `/media/...` o `/DATA/...`, rifiuta `..`/newline e fa fallback al default), `build_restore_env_command(backup_path)` (crea le 5 sottocartelle nel percorso scelto e scrive `alias backup=...` + `export BACKUP_DIR=...` in `/etc/profile.d/backup.sh`, con quoting `shlex.quote` e `posixpath`). Nuovo endpoint `GET /api/setup_info` (`default_backup_path`, `backup_paths`); `POST /api/setup_action` con `restore_env` accetta `backup_path` e lo restituisce normalizzato. Template: campo `#setup-backup-path` con datalist `#setup-backup-path-options` e anteprima dinamica `#setup-backup-path-label`, precompilato da `/api/setup_info` al caricamento (`loadSetupBackupPath()`); `runSetup()` invia `backup_path` per `restore_env`.
- **Test:** aggiornato `test_service_zima_thermal_policy.py` (versione `1.4.8`); nuovo `test_service_zima_release_v148.py` (7 test: versione, link chicohaager con `target`/`rel`, campo percorso backup e assenza di `Usb_1Tb/Backup`, default/fallback percorso, normalizzazione/comando restore con quoting, endpoint HTTP `/api/setup_info` e `/api/setup_action` con `run_on_host` mockato, README/NOTE v1.4.8 e crediti). Suite completa: **58 test, OK** (`python -B -m unittest discover -s . -p "test_service_zima_*.py"`).
- **README.md:** titolo `Service Zima (v1.4.8)`, nuova sezione `## Novità della v1.4.8` (profili CPU con anti-flapping 20s, percorso backup configurabile, crediti/link a chicohaager), v1.4.7 spostata in `### Novità della v1.4.7`, badge `v1.4.8`, API `/api/setup_info` e `/api/setup_action`, conteggio `58 test` e sezione "Licenza e crediti" aggiornata con link cliccabili.
- **README.md - Metodo B chiarito (backup `pre_readme_metodo_b_20261228`):** i tre comandi (`mkdir`, `cd`, `git clone`) sono ora in blocchi separati numerati, con il pulsante di copia per singolo comando; la nota sullo ZIP e' stata spostata fuori dal blocco bash.
- Richiede `docker restart service_zima` per caricare `app.py` e il template aggiornato.

### Revisione tecnica generale: hardening e ottimizzazione avvio (2026-12-28)
- Backup pre-revisione: `X:\AppData\service_zima_archivio\backup\pre_revisione_generale_20261228\` (18 file: app, moduli, template, test, docs, compose, requirements, .gitignore; esclusi `.env`, `stato/`, `integrato_cache/`). `APP_VERSION` resta `1.4.8`.
- **Sicurezza (`app.py`):**
  - `__HOME_INIT__` incorporato nella pagina tramite `_json_for_html_script()` (`<`, `>`, `&`, U+2028/U+2029 escapati): un nome/URL/icona con `</script>` non puo' piu' chiudere il tag script (XSS memorizzato).
  - `build_cron_command()`: `safe_name` sanitizzato in `[A-Za-z0-9._-]` prima di finire nel comando bash generato e nel nome report; elimina injection tramite nomi cartella con virgolette, `$()`, backtick (i percorsi restano quotati con `shlex.quote`).
  - CSRF `POST`: `_is_same_origin()` confronta esattamente scheme `http/https` e `netloc` dell'`Origin` con l'`Host` (prima bastava un suffisso `://Host`).
  - `Handler.timeout = 30` (connessioni lente), header `X-Content-Type-Options: nosniff` su HTML/JSON, `Cache-Control: no-store` sulle risposte JSON e 401.
  - `/api/mkdir`: rifiuta `.` e `..` e richiede che la cartella base esista davvero.
  - `fetch_dashboard_icon()`: download limitato a 2 MB.
  - Avvio: avviso nei log se `PANEL_PASS` non e' impostata.
- **Affidabilita' e concorrenza (`app.py`, `storage.py`):**
  - `run_on_host()`: `FileNotFoundError` (nsenter assente) e `TimeoutExpired` restituiscono `(127, ...)` / `(124, ...)` invece di sollevare eccezioni (evita HTTP 500 in `/api/power/preflight`).
  - Cache Docker/WUD (`get_container_status`, `get_wud_status`): lettura e aggiornamento sempre sotto lock.
  - `get_cpu_usage`, `get_cpu_core_usage`, `get_disk_io_stats`: stato globale protetto da lock.
  - `storage.is_safe_path()`: `/proc/self/mountinfo` letto una sola volta per chiamata invece che per ogni volume.
- **Avvio container (`docker-compose.yml`, `requirements.txt`):** `apt-get update/install` eseguito solo se manca uno dei comandi richiesti; `pip install -r requirements.txt` eseguito solo se il file contiene righe attive (oggi solo commenti). Nessuna dipendenza aggiunta.
- **Non modificato (annotato per il futuro):** `privileged: true`, `pid: host`, `/sys` rw e `docker.sock` restano necessari per sensori/profili CPU/azioni host; Basic Auth senza rate limit (usare `PANEL_PASS` e rete fidata); `storage.DEFAULT_REPORT_DIR` conserva il vecchio default `/media/Usb_1Tb/Backup/Report` con fallback `/DATA/Backup/Report`; `templates/index - Copia.html` e' una copia non usata e non e' nel backup Git.
- **Test:** nuovo `test_service_zima_review_20261228.py` (8 test: escaping JSON/pagina, sanitizzazione cron, `run_on_host`, same-origin/CSRF HTTP, `/api/mkdir`, limite icone). Suite completa: **66 test, OK** (`python -B -m unittest discover -s . -p "test_service_zima_*.py"`). `py_compile` OK. Sintassi JS del template verificata in Chrome headless: script inline 1/1 OK, 65 handler inline OK.
- **README.md:** conteggio test aggiornato a 66, elenco test con il nuovo file, sezione Sicurezza aggiornata con le protezioni introdotte.
- Richiede `docker restart service_zima` (e, per le modifiche a `docker-compose.yml`, `docker compose up -d`) per caricare `app.py`, `storage.py` e il compose aggiornati.

### Versione v1.4.9 - Hardening sicurezza, avvio ottimizzato e documentazione ZimaOS (2026-12-28)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_release_v149_20261228\` (`app.py`, `README.md`, `NOTE_REVISIONE.md`, `test_service_zima_release_v148.py`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.4.9"`; il badge `v__APP_VERSION__` mostra `v1.4.9`.
- Include la revisione tecnica generale descritta sopra: escaping sicuro del JSON nella pagina (`_json_for_html_script`), sanitizzazione dei nomi cartella in `build_cron_command`, controllo CSRF same-origin esatto, `Handler.timeout = 30`, header `nosniff`/`no-store`, validazione `/api/mkdir`, limite icone 2 MB, `run_on_host` con codici 127/124, lock su cache Docker/WUD e stato CPU/I/O, `/proc/self/mountinfo` letto una volta in `storage.is_safe_path`, avvio container con `apt-get`/`pip` condizionali.
- **README.md:** titolo `Service Zima (v1.4.9)`, nuova sezione `## Novità della v1.4.9`, v1.4.8 spostata in `### Novità della v1.4.8`, badge/verifica `v1.4.9`, conteggio `69 test`, elenco test aggiornato; nuova sezione `Cambio o aggiornamento del compose su ZimaOS (reimport da UI)` con verifica del progetto attivo, backup compose/dati, stop compose repo, rimozione tile e import dalla UI, note sul compose riscritto da ZimaOS.
- **Procedura operativa locale:** dettagli su backup, reimport e rollback del compose ZimaOS anche in `Z:\Dati\Documents\Progetto predefinito\AGENTS.md` (file locale al workspace, non versionato nel repo).
- **Test:** aggiornati `test_service_zima_release_v148.py` (feature e documentazione storica v1.4.8, placeholder versione) e `test_service_zima_thermal_policy.py` (versione `1.4.9`); nuovo `test_service_zima_release_v149.py` (3 test: versione, README/NOTE v1.4.9, procedura ZimaOS). Suite completa: **69 test, OK** (`python -B -m unittest discover -s . -p "test_service_zima_*.py"`).
- Pubblicazione GitHub da terminale host ZimaOS; richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `APP_VERSION` e mostrare `v1.4.9` nella barra superiore.

### Versione v1.5.6 - Barre CPU e RAM affiancate nelle card Docker della Home (2027-01-02)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v156_20270102\` (`app.py`, `backup_manager.py`, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, test aggiornati).
- `app.py`: `APP_VERSION = "1.5.6"`; `backup_manager.py`: aggiornato il riferimento di versione nel docstring.
- **`templates/index.html` (solo grafica card Docker Home):**
  - rimossi `.home-dk-card::after` / `.cpu-edge-hot` (barra CPU sovrapposta sul bordo) e la vecchia `.home-dk-card-bar` interna con stile `--cpu-bar`;
  - aggiunto un unico contenitore `.home-dk-card-bars` sul fondo della card (`position:absolute; left:0; right:0; bottom:0; display:flex; gap:3px; height:3px`) con due binari `.home-dk-card-rail` affiancati (`width:50%`, `flex:1 1 50%`):
    - sinistro `.home-dk-card-rail-cpu` con `cpuBar` 0–100% del binario, colore dinamico verde `#10b981` sotto il 50%, ambra `#f59e0b` tra 50% e 84% (`.is-mid`), rosso `#ef4444` da 85% in su (`.is-hot`), `title="CPU: ..."`;
    - destro `.home-dk-card-rail-ram` con percentuale RAM 0–100% del binario calcolata su `c.memory_limit` se presente e > 0, altrimenti sulla RAM totale host (`host_memory_bytes`/`mem_total_bytes` da `getHomeDkHostMemTotal`), colore `#38bdf8`, `title="RAM: ..."`;
  - nessun testo o legenda aggiunto dentro le card; `renderHomeDockerCards(containers, hostMemTotalBytes)` propaga la RAM host a `buildHomeDkCard`.
- **Test:** aggiunto `test_template_home_docker_cards_have_side_by_side_cpu_ram_bars` in `test_service_zima_home_docker_autonomy.py`; aggiornati `test_service_zima_backup_manager.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py` a `1.5.6`. Suite completa 103 test.
- **README.md:** titolo `Service Zima (v1.5.6)`, nuova sezione `## Novità della v1.5.6`, v1.5.5 spostata in `### Novità della v1.5.5`, badge/verifica `v1.5.6`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare il template aggiornato.

### Versione v1.5.5 - Rilevamento automatico metadati x-casaos, icone e gruppi Docker (2027-01-02)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v155_20270102\` (`app.py`, `backup_manager.py`, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, test aggiornati).
- `app.py`: `APP_VERSION = "1.5.5"`; `backup_manager.py`: aggiornato il riferimento di versione nel docstring.
- **Parser `x-casaos` (`extract_casaos_compose_meta`):** legge il blocco top-level `x-casaos:` del `docker-compose.yml` indicato dalla label `com.docker.compose.project.config_files` (se il file è accessibile nel container, con risoluzione relativa tramite `working_dir`), estrae `icon`, `port_map`, `scheme` (default `http`), `index` (default `/`) e `main`; supporta anche label container `x-casaos.*`/`casaos.*`/`com.casaos.*` (prioritarie sul compose). Cache in RAM `_CASAOS_COMPOSE_META_CACHE` indicizzata per `(path, st_mtime)` con lock.
- **Inspect container (`_fetch_container_meta`):** usa `Labels` dalla lista `/containers/json?all=1` e da `Config.Labels` di inspect; salva `casaos_meta`, `compose_service` e `compose_project` nella cache metadati; i dettagli container espongono anche questi campi.
- **`resolve_container_web_url`:** se `x-casaos.port_map` è presente (e `main` è assente o corrisponde al container tramite nome/servizio/progetto), costruisce subito l'URL con `scheme`, `host`, `port_map` e `index` — funziona in `network_mode: host` anche con `Ports` vuoto (es. `zima-vm-ui` → `http://<host>:5055`). Fallback invariato su porte pubblicate/ExposedPorts. `_BACKEND_NAME_SUFFIXES` esteso con `-backend`, `-frontend`, `-worker`.
- **`resolve_container_icon_url`:** priorità assoluta all'URL `icon` valido (`http://`/`https://`) da `x-casaos`; poi icone locali e slug Dashboard Icons con i nuovi alias `_ICON_SLUG_ALIASES` (`homeassistant` → `home-assistant`, `uptimekuma` → `uptime-kuma`, `librephotosproxy` → `librephotos`, più varianti con trattino). I wrapper `_build_container_web_url` / `_build_container_icon_url` restano per retrocompatibilità.
- **`classify_home_docker_group`:** priorità agli override manuali in `stato/docker_groups.json`; con `x-casaos.main` valorizzato il container main va in `main` e gli altri servizi dello stack in `support`; `_DOCKER_SUPPORT_NAME_SUFFIXES` esteso con `-backend` e `-frontend`.
- **Test:** nuova suite `test_service_zima_casaos_docker_meta.py` (7 test: parser compose/label/cache, web_url `network_mode: host` e `scheme`/`index`, icona Proxmox e priorità `x-casaos`, alias icone, classificazione main/support e override, suffissi backend/frontend, integrazione `_fetch_container_status_uncached` + `get_home_docker_telemetry`). Aggiornati `test_service_zima_backup_manager.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py` a `1.5.5`. Suite completa 102 test.
- **README.md:** titolo `Service Zima (v1.5.5)`, nuova sezione `## Novità della v1.5.5`, v1.5.4 spostata in `### Novità della v1.5.4`, badge/verifica `v1.5.5`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `app.py` aggiornato.

### Versione v1.5.4 - Primo avvio pulito senza seed + Esporta/Importa configurazione Backup (2026-12-30)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v154_20261230\` (`app.py`, `backup_manager.py`, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, `test_service_zima_backup_manager.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.5.4"`; nuovi endpoint `GET /api/backups/export` (JSON con `exported_at` e `jobs` senza stati runtime) e `POST /api/backups/import` (chiama `backup_manager.import_jobs(data)`, 200/400).
- **`backup_manager.py`:** rimossi `build_default_jobs()`/`parse_backup_base()` e il seed automatico: `load_jobs()` restituisce `[]` se `stato/backup_jobs.json` non esiste (nessun file scritto, file esistenti intatti). Aggiunti `export_jobs()` (campi di configurazione + `pre_backup_db`, senza `id`/`last_run`/`last_status`) e `import_jobs(payload)` (accetta lista o dict con `jobs`): valida ogni job con `normalize_job_payload`, aggiorna quelli con lo stesso `name` (case-insensitive) mantenendo id/stati, aggiunge gli altri con nuovi id/slug univoci, restituisce `imported`/`added`/`updated`/`skipped`/`errors`/`total`.
- **`templates/index.html`:** nella barra di `I miei Backup (Jobs)` aggiunti i pulsanti secondari `Esporta` (`exportBackupJobs` → download `service_zima_backup_jobs_YYYY-MM-DD.json`) e `Importa` (`triggerBackupImport` + `<input type="file" id="backup-import-file" accept=".json,application/json">`), con invio a `POST /api/backups/import` e riepilogo `Importati X job (aggiunti: N, aggiornati: M)`. Stato vuoto (`jobs.length === 0`) con riquadro pulito e pulsanti `+ Nuovo Backup` / `Importa JSON`.
- **Test:** `test_service_zima_backup_manager.py` sostituisce i test del seed con `test_first_start_on_clean_machine_is_empty`, aggiunge `test_export_and_import_jobs` e `test_export_import_endpoints`; `ReleaseV154DocsTests` aggiornata a v1.5.4; `test_service_zima_release_v149.py` e `test_service_zima_thermal_policy.py` aggiornati a `1.5.4`. Suite completa 95 test.
- **README.md:** titolo `Service Zima (v1.5.4)`, nuova sezione `## Novità della v1.5.4`, v1.5.3 spostata in `### Novità della v1.5.3`, badge/verifica `v1.5.4`.
- **Pubblicazione:** commit `5849f0d1880b183f61151a8553dc724a9766b7cc` su `origin/main`; tag annotato `v1.5.4` pubblicato su `origin` (oggetto tag `9b651f69caa8df47f6bd312069e04bd74c5a7fd5`, punta a `5849f0d`).
- **Verifica in produzione (31/12/2026):** UI attiva con badge `v1.5.4`, pulsanti `Esporta` / `Importa` visibili accanto a `+ Nuovo Backup`, riquadro Report a 5 colonne regolare; i job già presenti in `stato/backup_jobs.json` (`AppData`, `Config_YAML_Apps`, `immich`, `Backup_prova_video`, `navidrome`) sono rimasti intatti e visibili (nessun reset del seed).
- **Aggiornamento solo documentale (31/12/2026):** note README/NOTE allineate post-rilascio con esito verifica produzione; nessuna modifica a codice o template, nessun `docker restart` necessario.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `app.py`, `backup_manager.py` e il template aggiornato.

### Versione v1.5.3 - Riquadro Report card Job compatto: niente intestazione, riga esito a 5 colonne (2026-12-30)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v153_20261230\`.
- `app.py`: `APP_VERSION = "1.5.3"`.
- **`templates/index.html`:** rimosse le righe di intestazione interne `.backup-report-head` (titolo `Report`/`Avanzamento live` e stato) da `.backup-report-panel`; padding ridotto a `12px 14px`, barra `.backup-progress-track` senza margine superiore. Job fermo: griglia `.backup-metrics-grid.five` con 5 colonne (`repeat(5, minmax(0, 1fr))`) — `ESITO` colorato (`Completato` / `Interrotto` / `Errore` / `Mai eseguito`), `Dimensione totale`, `File trasferiti`, `Velocità`, `Data/ora esito`; in assenza di report i campi mostrano `—` e l'esito `Mai eseguito`. Job in corso: prima la barra full-width `.backup-progress-track`/`.backup-progress-fill`, poi la griglia a 4 colonne `Copiati`, `Avanzamento`, `Velocità`, `Mancano`. Media query `< 768px` a 2 colonne anche per la variante `.five`. Aggiunto colore `.backup-report-status.unknown`.
- **Test:** `test_service_zima_backup_manager.py` (`ReleaseV153DocsTests`), `test_service_zima_release_v149.py` (versione/README 1.5.3), `test_service_zima_thermal_policy.py` (versione 1.5.3) aggiornati. Suite completa 94 test.
- **README.md:** titolo `Service Zima (v1.5.3)`, nuova sezione `## Novità della v1.5.3`, v1.5.2 spostata in `### Novità della v1.5.2`, badge/verifica `v1.5.3`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare il template aggiornato.

### Versione v1.5.2 - Pulsante Ferma backup e layout riquadro Report card Job (2026-12-30)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v152_20261230\` (`app.py`, `backup_manager.py`, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, `test_service_zima_backup_manager.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.5.2"`; nuovo endpoint `POST /api/backups/<id>/stop` (alias `POST /api/backups/jobs/<id>/stop`) che chiama `backup_manager.stop_job`; `report_status()` riconosce `ESITO: INTERROTTO DALL'UTENTE` come stato `stopped`.
- **`backup_manager.py`:** nuovo dizionario thread-safe `_RUNNING_PROCESSES` (registrazione del `Popen` attivo per `job_id` in `_run_streaming`, con `_STOP_REQUESTS` per distinguere l'interruzione volontaria); `VALID_STATUSES` include `stopped`; nuova `stop_job(job_id)` che invia `SIGTERM` (gruppo di processi su POSIX) e dopo 3 secondi `SIGKILL`, scrive `ESITO: INTERROTTO DALL'UTENTE (DD/MM/YYYY HH:MM:SS)`, imposta `last_status = "stopped"` e rilascia il lock; il worker controlla lo stop richiesto prima di ogni fase e non sovrascrive l'esito con un errore; `summarize_report_text()` e `job_public_view()` gestiscono lo stato `stopped`.
- **`templates/index.html`:** pulsante attivo rosso/arancione `Ferma` (`stopBackupJob`) accanto a `In corso...` per i job in esecuzione, che chiama `POST /api/backups/<id>/stop`; etichetta `Interrotto` e pallino arancione per lo stato `stopped`; riquadro Report delle card Job riscritto con `.backup-job-card`, `.backup-job-header`, `.backup-report-panel`, barra `.backup-progress-track`/`.backup-progress-fill`, griglia `.backup-metrics-grid` a 4 colonne (`.backup-metric-item`/`.backup-metric-label`/`.backup-metric-value`) e azioni `.backup-job-actions`; stato in corso con `Copiati`, `Avanzamento`, `Velocità`, `Mancano`; stato fermo con `Dimensione totale`, `File trasferiti`, `Velocità`, `Data/ora esito` (formattata `DD/MM/YYYY HH:MM:SS`); media query a 2 colonne sotto 768px.
- **Test:** `test_service_zima_backup_manager.py` aggiunge `test_stop_job_terminates_process_updates_report_and_releases_lock`, verifica gli endpoint `/api/backups/<id>/stop` e `/api/backups/jobs/<id>/stop` (200/400) e i marker template/README v1.5.2; aggiornati `test_service_zima_release_v149.py` e `test_service_zima_thermal_policy.py` per `APP_VERSION = "1.5.2"`. Suite completa 94 test.
- **README.md:** titolo `Service Zima (v1.5.2)`, nuova sezione `## Novità della v1.5.2`, v1.5.1 spostata in `### Novità della v1.5.1`, badge/verifica `v1.5.2`, conteggio 94 test, API `POST /api/backups/<id>/stop`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `app.py`, `backup_manager.py` e il template aggiornato.

### Versione v1.5.1 - Rifiniture `2. Crea Backup`: destinazione, Cron personalizzato, report nelle card (2026-12-30)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v151_20261230\` (`app.py`, `backup_manager.py`, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, `maintenance.py`, `storage.py`, `test_service_zima_backup_manager.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.5.1"`; nuovo endpoint `GET /api/backups/cron-preview?expr=...` (normalizza l'espressione con il parser Python e restituisce le prossime 3 esecuzioni o l'errore); `/api/report_read` accetta `full=1` per leggere l'intero `report_*.txt` (senza parametro resta la coda di 250 righe per compatibilità).
- **`backup_manager.py`:** `VALID_SCHEDULE_TYPES` include `cron`; nuovo campo job `schedule_cron` (default vuoto, retrocompatibile con i job esistenti). Aggiunti `parse_cron_expression()` / `normalize_cron_expression()` / `is_valid_cron_expression()` per cron a 5 campi (`min ora giorno mese sett`) con `*`, numeri, liste `,`, intervalli `-` e step `*/N` (domenica `0` o `7`). `next_run_times()` e `find_due_candidate()` gestiscono `cron`; `scheduler_tick()` salva `last_fired_ts` per consentire più esecuzioni nello stesso giorno senza duplicati. Aggiunti `summarize_report_text()` / `summarize_report()` (esito, data/ora, dimensione totale, file trasferiti, dati trasferiti, velocità/ETA dal `.progress`) e `report_file`/`report_summary` in `job_public_view()`.
- **`templates/index.html`:** pulsante `Sfoglia cartelle...` accanto alla sottocartella di destinazione (modale `/api/browse` dalla radice del disco selezionato, conversione in `dest_subpath` relativo); quarta opzione `Cron personalizzato` con campo a 5 campi, legenda/esempi e prossime 3 esecuzioni live via `/api/backups/cron-preview`; riquadro report in ogni card job (riepilogo da `report_summary` o barra/percentuale/byte/velocità/ETA live da `/api/report_progress`), pulsante `Report completo` con modale (`/api/report_read?full=1`); sezione richiudibile `Altri Report (Manutenzione / Sistema)` in fondo a `I miei Backup (Jobs)`; rimossa la scheda `4. Report` dalla barra superiore (schede rinominate `4. Cestini`, `5. Post-Installazione & Tuning`, `6. File duplicati`, pannello/ID storici mantenuti).
- **Test:** `test_service_zima_backup_manager.py` ampliata con test di parsing/validazione cron, prossime esecuzioni e scheduler cron, riepilogo report, endpoint `/api/backups/cron-preview`, marker template v1.5.1; aggiornati `test_service_zima_release_v149.py` e `test_service_zima_thermal_policy.py` per `APP_VERSION = "1.5.1"`.
- **README.md:** titolo `Service Zima (v1.5.1)`, nuova sezione `## Novità della v1.5.1`, v1.5.0 spostata in `### Novità della v1.5.0`, badge/verifica `v1.5.1`, API `/api/backups/cron-preview` e `/api/report_read?full=1`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `app.py`, `backup_manager.py` e il template aggiornato.

### Versione v1.5.0 - Gestore backup autonomo `2. Crea Backup` (2026-12-30)
- Backup pre-modifica: `X:\AppData\service_zima_archivio\backup\pre_v150_20261230\` (`app.py`, `backup_manager.py` nuovo, `templates/index.html`, `README.md`, `NOTE_REVISIONE.md`, `maintenance.py`, `storage.py`, `test_service_zima_release_v149.py`, `test_service_zima_thermal_policy.py`).
- `app.py`: `APP_VERSION = "1.5.0"`; il badge `v__APP_VERSION__` mostra `v1.5.0`. Configurato `backup_manager` con `STATE_DIR`, `_atomic_write_json` e `get_default_backup_path()`. Aggiunti gli endpoint REST `GET /api/backups/jobs`, `POST /api/backups/jobs`, `PUT /api/backups/jobs/<id>`, `DELETE /api/backups/jobs/<id>`, `POST /api/backups/jobs/<id>/run` e `GET /api/backups/folder-stats?path=...`; `do_PUT`/`do_DELETE` con controllo CSRF same-origin; in `__main__` pulizia lock stale, caricamento/seed job e avvio di `backup_manager.backup_scheduler_loop` in thread demone.
- **`backup_manager.py` (nuovo modulo, solo libreria standard):**
  - Persistenza dei job in `stato/backup_jobs.json` e stato scheduler in `stato/backup_scheduler_state.json` con scrittura atomica; seed iniziale di 4 job standard solo se `backup_jobs.json` non esiste (Immich libreria+DB `report_slug:immich` `mode:sync`, pre-backup `immich-postgres`/`postgres` → `Backup/Immich_DB` retention 7, ore 02:00; AppData 03:00; Navidrome 04:00; apps YAML `/var/lib/casaos/apps` 06:00).
  - Validazione campi (modalità `backup`/`sync`/`move`, orario `HH:MM`, giorni settimanali, sottocartella relativa senza `..`, container/utente DB sanitizzati, retention 1-3650), generazione automatica nome e slug, prossime 3 esecuzioni e finestra scheduler anti-riavvio `(window_start, now_ts]` con `last_date` per job.
  - Comando rsync con `--info=progress2`, esclusioni `--exclude=...` e opzioni per modalità (`sync` con `--delete`, `move` con `--remove-source-files` e rimozione cartelle vuote); preflight percorsi/mount con `storage.is_safe_path()`/`is_disk_mounted()` e blocco `sync`/`move` su volumi di rete.
  - Pre-backup DB opzionale: `set -o pipefail` + `docker exec <container> pg_dumpall --clean --if-exists --username=<user> | gzip > <file>.sql.gz` (scrittura su `.tmp` + `mv` atomico, esecuzione via `nsenter` se disponibile) con rotazione dei dump più vecchi di `retention_days`.
  - Worker in thread daemon senza timeout, lock atomico `/tmp/zima_backup_job_<id>.lock` con recupero lock stale, report `report_<slug>.txt` compatibile con `4. Report` (`=========================================`, `INIZIO <OP> (<slug>): <data>`, ultime 20 righe `--stats` filtrate, `ESITO: COMPLETATO CON SUCCESSO (...)` / `ESITO: ERRORE DURANTE L OPERAZIONE (...)`), progress `report_<slug>.progress` con `START <OP> <src> <dst>` e output rsync.
  - `folder_stats()` con limite ~20.000 file / 1,5 s e flag `exact`.
- **`templates/index.html`:** scheda `2. Prepara Script` rinominata `2. Crea Backup` e sostituita con vista lista `I miei Backup (Jobs)` (card job con nome, badge modalità/DB, toggle Attivo, origine→destinazione, pianificazione, ultimo esito, azioni Esegui ora / Report / Modifica / Elimina) e wizard Nuovo/Modifica Backup (tipo operazione, origine con modale browser `/api/browse` e stima `/api/backups/folder-stats`, destinazione con card dischi da `/api/disks` e sottocartella, Avanzate con nome job, pianificazione daily/weekly/manual con anteprima 3 prossime esecuzioni, esclusioni, pre-backup DB). Stile dark coerente con la UI esistente e polling stato job ogni 4 s.
- **Test:** nuova suite `test_service_zima_backup_manager.py` (CRUD e persistenza in `STATE_DIR`, seed 4 job standard, validazione, prossime esecuzioni, finestra scheduler anti-riavvio, comando rsync con esclusioni e modalità, script `pg_dumpall` con `pipefail` e rotazione dump, lock atomico e recupero stale, blocco `sync`/`move` su rete e mount mancanti, worker con report/progress, `folder_stats`, endpoint HTTP CRUD/run/CSRF, doc v1.5.0). Aggiornati `test_service_zima_release_v149.py` e `test_service_zima_thermal_policy.py` per `APP_VERSION = "1.5.0"`.
- **README.md:** titolo `Service Zima (v1.5.0)`, nuova sezione `## Novità della v1.5.0`, v1.4.9 spostata in `### Novità della v1.4.9`, badge/verifica `v1.5.0`, tabella dati con `backup_jobs.json`/`backup_scheduler_state.json`, struttura con `backup_manager.py` e nuovo test, conteggio `89 test`, API `/api/backups/*`.
- Richiede `sudo docker restart service_zima` (o riavvio dalla UI) per caricare `backup_manager.py`, `app.py` e il template aggiornato; al primo avvio viene creato `stato/backup_jobs.json` con i 4 job standard.

## Prossimi sviluppi (TODO)
- Nessuno al momento. (Rilascio v1.4.9 completato il 2026-12-28: hardening sicurezza, lock/affidabilita', avvio container ottimizzato e procedura ZimaOS documentata. Lo stato live `stato/thermal_policy.json` conserva ancora le soglie precedenti finche' non viene rimosso/risalvato dalla UI.)

## Licenza e crediti

Progetto personale `malzanidiego-code/service_zima`.
- **Holger Kuehn (`chicohaager`) - progetti open source ZimaOS integrati o supportati:** si ringrazia Holger Kuehn per gli strumenti comunitari rilasciati sotto **Licenza MIT**, richiamati come installer/task esterni senza redistribuzione del codice: [Cron](https://github.com/chicohaager/cron), [ZVM-Extra](https://github.com/chicohaager/ZVM-Extra) e [ZimaOS Module Manager](https://github.com/chicohaager/zimaos-module-manager).
- **Altre dipendenze scaricate al primo avvio:** [Czkawka CLI](https://github.com/qarmin/czkawka) (`qarmin/czkawka`, licenza MIT) e [Dashboard Icons](https://github.com/homarr-labs/dashboard-icons) (`homarr-labs/dashboard-icons`).

### Completamento rilascio GitHub e verifica su macchina pulita (v1.4.7)
- **Repository GitHub (`malzanidiego-code/service_zima`):** inizializzato tracking Git su `/DATA/AppData/service_zima`, pubblicato commit pulito `v1.4.7` (17 file tracciati, `.env` e `stato/` esclusi da `.gitignore`) e creata la release ufficiale `v1.4.7 Latest`.
- **Documentazione visiva (`README.md`):** aggiunta sezione `## Screenshot` con 5 schermate ad alta risoluzione (Home, Profili CPU, Report, Post-Installazione, File duplicati).
- **Collaudo end-to-end su macchina vergine:** verificata l'installazione da zero partendo dalla repository GitHub (clonazione, download automatico `Czkawka CLI 12.0.2` con verifica checksum, auto-creazione cartelle `stato/`/`icone/`/`integrato_cache/`, importazione su scrivania ZimaOS e gestione opzionale password via `.env`).
- **Spunti per la prossima revisione (`v1.4.8`):**
  - Aggiungere in `README.md` e UI (schede 2 e 6) i crediti ufficiali a Holger Kuehn (`@chicohaager`, licenza MIT) per *Cron*, *Module Manager* e *ZVM-Extra*.
  - Valutare l'aggiunta dei metadati `x-casaos` in `docker-compose.yml` per il riconoscimento automatico dell'icona anche con avvio `docker compose up -d` da terminale.
