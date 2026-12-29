# Service Zima (v1.4.9)

Pannello di controllo web per ZimaOS (compatibile anche con CasaOS e Docker standard) pensato per la gestione quotidiana del server di casa: telemetria CPU/RAM/GPU/dischi, profili CPU con controllo termico automatico e storico 24H, backup con rsync e cron, scansione notturna dei duplicati, gestione cestini nascosti, SMART, alimentazione, collegamenti Home e rilevamento automatico dei container Docker attivi.

L'applicazione usa **solo la libreria standard di Python 3.11**: non richiede librerie Python esterne, database esterni o servizi aggiuntivi oltre al socket Docker (per la telemetria dei container).

## Screenshot
<img width="1867" height="1126" alt="home_" src="https://github.com/user-attachments/assets/2e2da4db-d561-41d0-a0b8-1b58cf8533ee" />
<img width="1855" height="1207" alt="01_" src="https://github.com/user-attachments/assets/a2441ef2-22dd-457b-b857-0f035b964a0e" />
<img width="1850" height="801" alt="04_" src="https://github.com/user-attachments/assets/63bef2a7-ce79-4eea-a28b-761c0f5cf1b6" />
<img width="1868" height="810" alt="06_" src="https://github.com/user-attachments/assets/083c6fd5-af76-444e-8184-e8547b1fcc0f" />
<img width="1862" height="775" alt="07_" src="https://github.com/user-attachments/assets/d66b7f15-ab52-478a-b3f0-983731fbbc61" />

## Novità della v1.4.9

- **Hardening sicurezza**: escaping sicuro del JSON incorporato nella pagina (`<`, `>`, `&`, U+2028/U+2029), sanitizzazione dei nomi cartella nei comandi Cron, controllo CSRF con confronto esatto di `Origin` e `Host`, timeout di 30 secondi per connessione, header `X-Content-Type-Options: nosniff` e `Cache-Control: no-store`, validazione di `/api/mkdir`, limite di 2 MB nel download delle icone e avviso nei log se `PANEL_PASS` non è impostata.
- **Affidabilità e concorrenza**: `run_on_host()` restituisce errori controllati se `nsenter` manca o va in timeout; cache Docker/WUD e stato globale di CPU/I/O protetti da lock; `storage.is_safe_path()` legge `/proc/self/mountinfo` una sola volta per chiamata.
- **Avvio container più rapido**: `apt-get update/install` eseguito solo se manca uno dei comandi richiesti e `pip install -r requirements.txt` solo se il file contiene dipendenze attive.
- **ZimaOS**: documentata la procedura corretta di backup e reimport del compose dalla UI, con verifica del progetto che gestisce il container.
- **Test**: nuova suite di hardening (`test_service_zima_review_20261228.py`, 8 test) e test di release v1.4.9; suite completa 69 test.

### Novità della v1.4.8

- **Profili CPU calibrati e anti-flapping termico**: profili `performance` (Turbo 80% · 25W / 35W), `balance` (Turbo 70% · 15W / 25W) ed `eco` (Turbo OFF · 10W / 15W) con `max_perf_pct` e limiti RAPL, regolatore termico con soglie 78/65°C e 85/72°C e cooldown anti-flapping di 20 secondi sui riallineamenti nella stessa fascia.
- **Percorso di backup configurabile nel Kit Post-Installazione**: la Card 3 del Tab 6 non usa più `Usb_1Tb/Backup` fisso; il campo *Percorso di backup* viene precompilato con il primo disco esterno rilevato in `/media` da `storage.py` (`<disco>/Backup`, fallback `/media/Backup`), aggiorna la descrizione ed è passato a `POST /api/setup_action` per creare le cartelle e scrivere alias/`BACKUP_DIR` in `/etc/profile.d/backup.sh` su qualsiasi server.
- **Crediti e link diretti a chicohaager (Holger Kuehn)**: link esterni all'app Cron (`https://github.com/chicohaager/cron`) nel Tab 2, a ZimaOS Module Manager (`https://github.com/chicohaager/zimaos-module-manager`) e ZVM-Extra (`https://github.com/chicohaager/ZVM-Extra`) nel Tab 6, con crediti dedicati nella sezione *Licenza e crediti*.

### Novità della v1.4.7

- **RAM netta Docker senza Page Cache**: la memoria mostrata per ogni container e nella Home sottrae la page cache (cgroup v1 e v2), quindi il valore riflette la RAM realmente usata dal processo.
- **SSH selettivo sui nodi Home**: ogni collegamento della Home puo' avere il pulsante SSH opzionale (`ssh_enabled`), con target personalizzabile; i nodi server storici restano compatibili.
- **Home: Applicazioni principali / Servizi di supporto**: i container attivi sono divisi in *Applicazioni principali* e in un sotto-riquadro richiudibile *Servizi di supporto / Infrastruttura*. La classificazione automatica sposta nel supporto i container senza icona personalizzata o con nomi che terminano in `-postgres`, `-redis`, `-meilisearch`, `-machine-learning`, `-agent`, `-db`, `-worker`. Ogni card ha un piccolo pulsante per spostarla tra i due gruppi; le scelte manuali sono salvate in `stato/docker_groups.json` (`GET/POST /api/home/docker/group`).
- **Profili 24H**: barra termica con la timeline delle ultime 24 ore dei profili CPU (Performance / Bilanciato / Eco), percentuali, numero di cambi e ultimo cambio automatico.
- **File duplicati: stato chiaro della scansione**: pannello dedicato durante scansione, interruzione, errore e completamento, con fase attiva, cartella analizzata, file elaborati e spiegazione dei risultati parziali.
- **Cestini standard deduplicati**: rilevamento di `.trash`, `.Trash`, `.Trash-*`, `.recycle`, `.Trashes` e `$RECYCLE.BIN` su dischi locali/USB, con deduplica per inode (`st_dev`, `st_ino`) ed esclusione di quarantena duplicati e mount cloud FUSE (`onedrive_*`, `dropbox_*`). I cestini con soli file di sistema (`desktop.ini`, `Thumbs.db`, ecc.) sono mostrati come vuoti; lo svuotamento forza i permessi read-only e riporta gli errori per singola card.
- **Primo avvio su macchina pulita**: `stato/`, `stato/icons/`, `icone/` e `integrato_cache/` vengono create automaticamente all'avvio; l'assenza di file JSON/log (`home_links.json`, `thermal_policy.json`, `docker_groups.json`, `storico_profili_cpu.log`, ecc.) usa valori di default puliti senza errori.
- **Percorsi portabili**: tutti i percorsi interni sono relativi alla cartella dell'app (`/app` nel container, bind mount di `/DATA/AppData/service_zima`); l'app funziona anche avviata da una copia pulita della repository.

## Requisiti

- ZimaOS, CasaOS o Docker Engine con Docker Compose v2.
- Architettura `amd64` per il download automatico di Czkawka CLI (opzionale: senza Czkawka resta disponibile il motore integrato SHA-256).
- Accesso a Internet al primo avvio del container (installazione pacchetti di sistema e download di Czkawka; l'app funziona comunque se Czkawka non e' disponibile).
- Porta `8095/tcp` libera (configurabile in `docker-compose.yml`).

## Installazione rapida su ZimaOS

### Metodo A - Importa Docker Compose su ZimaOS (consigliato)

1. Copia la cartella della repository (o almeno `docker-compose.yml`, `app.py`, `storage.py`, `maintenance.py`, `czkawka_parser.py`, `requirements.txt` e la sottocartella `templates/`) in `/DATA/AppData/service_zima` sull'host ZimaOS.
   ```bash
   sudo mkdir -p /DATA/AppData/service_zima
   # copiare qui i file della repository, mantenendo templates/index.html
   ```
2. (Consigliato) Crea `/DATA/AppData/service_zima/.env` per proteggere il pannello con Basic Auth e abilitare WUD:
   ```bash
   cat > /DATA/AppData/service_zima/.env <<'EOF'
   PANEL_PASS=scegli-una-password
   PANEL_USER=admin
   # Opzionali per il badge UPD (What's Up Docker):
   # WUD_URL=http://192.168.1.132:3000
   # WUD_USER=admin
   # WUD_PASS=password-wud
   EOF
   ```
   Se `.env` non esiste il pannello funziona ma **senza autenticazione**: impostare `PANEL_PASS` prima di esporlo in rete.
3. Apri ZimaOS -> **App / Docker** -> **Importa** -> **Docker Compose**, incolla il contenuto di `docker-compose.yml` (oppure carica il file) e conferma.
4. Attendi il primo avvio: il container installa i pacchetti di sistema, verifica/installa Czkawka CLI 12.0.2 con checksum, crea automaticamente `stato/`, `stato/icons/`, `icone/` e `integrato_cache/` e avvia `app.py`.
5. Apri `http://<IP-del-server>:8095/` (es. `http://192.168.1.132:8095/`), accedi con `PANEL_USER` / `PANEL_PASS` se hai creato `.env`, e verifica che la barra superiore mostri **v1.4.9**.

### Metodo B - Clonazione o download da GitHub in `/DATA/AppData/service_zima`

Esegui i tre comandi in sequenza nello stesso terminale:

1. Crea la cartella:
   ```bash
   sudo mkdir -p /DATA/AppData/service_zima
   ```
2. Entra nella cartella:
   ```bash
   cd /DATA/AppData/service_zima
   ```
3. Clona la repository:
   ```bash
   sudo git clone https://github.com/malzanidiego-code/service_zima.git .
   ```

In alternativa al punto 3, scarica lo ZIP da GitHub ed estrailo in `/DATA/AppData/service_zima`.

La cartella `/DATA/AppData/service_zima` deve contenere direttamente `app.py` e la sottocartella **`templates/index.html`** (non spostare o rinominare `templates/`: l'app carica la UI da `templates/index.html` all'avvio).

Poi avvia il container:

```bash
cd /DATA/AppData/service_zima
sudo docker compose up -d
sudo docker compose logs -f service_zima   # attendere "service_zima avviato sulla porta 8095"
```

Per aggiornare in seguito:

```bash
cd /DATA/AppData/service_zima
sudo git pull
sudo docker compose up -d --force-recreate
```

### Metodo C - Docker Compose generico (fuori da ZimaOS)

`docker-compose.yml` monta `/DATA/AppData/service_zima:/app`: su un host Linux diverso crea la cartella `/DATA/AppData/service_zima` e copia qui i file, oppure modifica il primo volume del compose puntandolo alla cartella desiderata (es. `./:/app`). Gli altri mount (`/DATA`, `/media`, `/sys`, `/var/run/docker.sock`) sono opzionali per il solo avvio: senza di essi l'app parte comunque e mostra i dati disponibili.

### Cambio o aggiornamento del compose su ZimaOS (reimport da UI)

Se l'app è stata importata dalla UI di ZimaOS, il container è gestito da un compose di ZimaOS in `/var/lib/casaos/apps/<appid>/docker-compose.yml`, non da `/DATA/AppData/service_zima/docker-compose.yml`. In quel caso non lanciare `docker compose up -d` dalla cartella del repo: userebbe lo stesso nome container/porta 8095.

1. Verifica quale progetto gestisce il container:
   ```bash
   sudo docker inspect service_zima --format 'dir={{index .Config.Labels "com.docker.compose.project.working_dir"}}'
   ```
   Se `dir` è `/var/lib/casaos/apps/<appid>`, segui questa procedura.
2. Esegui il backup del compose ZimaOS e dei dati critici (`.env`, `stato/`, `icone/`, codice), senza toccare `/DATA/AppData/service_zima`:
   ```bash
   sudo mkdir -p /DATA/AppData/service_zima_archivio/backup/pre_reimport_zimaos_YYYYMMDD
   sudo cp -a /var/lib/casaos/apps/<appid>/docker-compose.yml /DATA/AppData/service_zima_archivio/backup/pre_reimport_zimaos_YYYYMMDD/docker-compose.zimaos.yml
   sudo tar -C /DATA/AppData --exclude='service_zima/integrato_cache' --exclude='service_zima/tools' --exclude='service_zima/.cache' --exclude='service_zima/__pycache__' -czf /DATA/AppData/service_zima_archivio/backup/pre_reimport_zimaos_YYYYMMDD/service_zima_dati.tar.gz service_zima
   ```
3. Se è attivo un container avviato dal compose del repo, fermalo con `cd /DATA/AppData/service_zima && sudo docker compose down` (non usare `down -v`). Rimuovi poi la vecchia tile da ZimaOS senza confermare la cancellazione dei dati dell'app.
4. Mostra il compose aggiornato con `sudo cat /DATA/AppData/service_zima/docker-compose.yml` e importalo in ZimaOS da **App/Docker → Importa → Docker Compose**, incollando tutto il YAML. ZimaOS assegna un nuovo `<appid>` e può riscrivere il compose (`name` omesso, `network_mode: bridge`, `memory: 1.56GB` equivalente a `1675037245` byte, `command` in stile `>`): sono differenze normali.
5. Verifica l'avvio con `sudo docker logs --tail=30 service_zima` (deve comparire `service_zima avviato sulla porta 8095`) e controlla che la pagina mostri la versione aggiornata. Dopo l'import, eventuali modifiche al compose del repo non aggiornano da sole il compose di ZimaOS: va ripetuto l'import dalla UI.

## Configurazione (file `.env`)

| Variabile | Default | Descrizione |
|---|---|---|
| `PANEL_USER` | `admin` | Utente Basic Auth del pannello |
| `PANEL_PASS` | vuota | Password Basic Auth; se vuota il pannello non chiede credenziali |
| `WUD_URL` | vuota | URL di What's Up Docker per il badge `UPD` |
| `WUD_USER` | `admin` | Utente WUD |
| `WUD_PASS` | vuota | Password WUD |
| `GLANCES_URL` | `http://127.0.0.1:61208` | URL Glances per GPU/I/O dischi |
| `PORT` | `8095` | Porta di ascolto interna (deve coincidere con la porta pubblicata) |

Il file `.env` viene letto dal container solo se presente (in `/app/.env`) e non va mai caricato su GitHub (e' escluso da `.gitignore`).

## Primo avvio e dati generati

All'avvio l'app crea automaticamente le cartelle necessarie e usa valori di default se i file non esistono:

| Percorso (relativo a `/app`) | Creato/gestito | Contenuto |
|---|---|---|
| `stato/` | automatico | Stato persistente dell'app |
| `stato/icons/` | automatico | Icone locali dei container Home (`/api/home/icon/<file>`) |
| `stato/home_links.json` | al primo salvataggio | Collegamenti e gruppi della Home |
| `stato/thermal_policy.json` | al primo salvataggio | Regolatore termico automatico |
| `stato/docker_groups.json` | al primo salvataggio | Override manuali gruppi Docker Home |
| `stato/storico_profili_cpu.log` | in append | Storico cambi profilo CPU (widget Profili 24H) |
| `stato/nightly_scan*.json` | al primo uso | Configurazione, storico e stato scansione notturna |
| `icone/` | automatico | Icone scaricate da `/api/fetch-icon` |
| `integrato_cache/` | automatico | Cache SQLite degli hash per i duplicati |
| `tools/czkawka_cli` | dal compose | Binario Czkawka CLI 12.0.2 (non versionato) |
| `.env` | manuale, opzionale | Credenziali e integrazioni (non versionato) |

Tutte le cartelle e i file locali sono esclusi dal repository tramite `.gitignore`.

## Profili CPU e regolatore termico

I tre profili hardware scrivono su sysfs (`intel_pstate`, `cpufreq` e RAPL). `max_perf_pct` viene scritto prima di `no_turbo`: nel profilo Eco riporta il limite al 100% prima di disattivare il Turbo, evitando che la frequenza base resti limitata dai profili precedenti.

| Profilo | Turbo / `max_perf_pct` | EPP | RAPL PL1 / PL2 | Etichetta UI |
|---|---|---|---|---|
| `performance` | Turbo ON · `no_turbo=0` · `max_perf_pct=80` | `performance` | 25W / 35W (`25000000` / `35000000` µW) | Turbo 80% · 25W / 35W |
| `balance` | Turbo ON · `no_turbo=0` · `max_perf_pct=70` | `balance_power` | 15W / 25W (`15000000` / `25000000` µW) | Turbo 70% · 15W / 25W |
| `eco` | `max_perf_pct=100` poi Turbo OFF · `no_turbo=1` | `power` | 10W / 15W (`10000000` / `15000000` µW) | Turbo OFF · 10W / 15W |

Soglie predefinite del regolatore termico automatico (`stato/thermal_policy.json`, valori usati finché il file non esiste):

| Fascia | Ingresso | Rientro | Profilo predefinito |
|---|---|---|---|
| Fascia 1 - Fresco | sotto 78.0°C | - | `performance` |
| Fascia 2 - Carico sostenuto | 78.0°C | 65.0°C | `balance` |
| Fascia 3 - Protezione termica | 85.0°C | 72.0°C | `eco` |

Il regolatore controlla la temperatura ogni 3 secondi. Un cambio di fascia applica il profilo immediatamente; se la fascia resta invariata ma il profilo hardware rilevato differisce da quello atteso (riallineamento esterno, ad esempio un daemon dell'host), l'applicazione avviene solo se sono trascorsi almeno 20.0 secondi dall'ultima scrittura hardware, evitando conflitti continui e righe duplicate in `stato/storico_profili_cpu.log`.

## Struttura della repository

```text
service_zima/
├── app.py                               # Server HTTP, API REST, Home/Docker, profili CPU, duplicati, backup
├── storage.py                           # Rilevamento volumi dinamici, cestini standard, percorsi sicuri
├── maintenance.py                       # Scansione/svuotamento cestini, progresso report
├── czkawka_parser.py                    # Parser JSON di Czkawka CLI
├── templates/
│   └── index.html                       # Interfaccia web completa (Home, Profili 24H, Cestini, Duplicati, ...)
├── docker-compose.yml                   # Compose pronto per ZimaOS/CasaOS/Docker (porta 8095, privileged, mount)
├── requirements.txt                     # Dipendenze Python (nessuna: solo libreria standard)
├── .gitignore                           # Esclude stato/, icone/, cache, .env, log, sqlite, smoke
├── README.md                            # Questo documento
├── NOTE_REVISIONE.md                    # Storico dettagliato delle revisioni
└── test_service_zima_*.py               # Suite di test automatici (unittest, 69 test)
    ├── test_service_zima_cpu_percent.py          # Percentuale CPU Docker per container
    ├── test_service_zima_docker_groups.py        # Gruppi Home, override JSON, endpoint /api/home/docker/group
    ├── test_service_zima_docker_memory.py        # RAM netta Docker, SSH Home, endpoint HTTP
    ├── test_service_zima_dup_ui.py               # Pannello stato scansione File duplicati
    ├── test_service_zima_home_docker_autonomy.py # Telemetria Home autonoma da home_links.json
    ├── test_service_zima_release_v148.py         # Link chicohaager, percorso backup configurabile, documentazione v1.4.8
    ├── test_service_zima_release_v149.py         # Versione e documentazione v1.4.9, hardening e compose ZimaOS
    ├── test_service_zima_review_20261228.py      # Hardening: escaping JSON in pagina, cron, CSRF Origin, mkdir, run_on_host, icone
    ├── test_service_zima_thermal_policy.py       # Profili CPU, regolatore termico, anti-flapping, Profili 24H, endpoint HTTP
    └── test_service_zima_trash_cleanup.py        # Cestini standard, dedup inode, svuotamento read-only
```

## Test

Dalla cartella dell'app (i test usano percorsi relativi alla propria posizione e creano/cancellano le proprie cartelle temporanee):

```bash
python -m unittest discover -s . -p "test_service_zima_*.py" -v
```

Oppure singolarmente, ad esempio:

```bash
python test_service_zima_docker_groups.py
python test_service_zima_trash_cleanup.py
python test_service_zima_thermal_policy.py
```

I test non richiedono Docker, ZimaOS o file di stato preesistenti: possono essere eseguiti anche su una copia pulita della repository (macchina nuova) con Python 3.10+.

## API principali

- `GET /` - interfaccia web (versione in `__APP_VERSION__` / `APP_VERSION`)
- `GET /api/home/docker` - telemetria container attivi con `ui_group` (`main` / `support`)
- `GET|POST /api/home/docker/group` - lettura/salvataggio override gruppi (`{"name": "<container>", "group": "main" | "support" | "auto"}`)
- `GET /api/thermal/history-24h` - timeline Profili 24H
- `GET /api/trash/scan`, `POST /api/trash/empty` - scansione e svuotamento cestini standard
- `GET /api/duplicates/status`, `POST /api/duplicates/start|cancel|action` - scansione duplicati e azioni
- `GET /api/reports`, `GET /api/report_progress`, `GET /api/status` - report backup e stato del pannello
- `GET /api/setup_info` - percorso di backup predefinito (primo disco esterno in `/media` + `/Backup`, fallback `/media/Backup`) e percorsi rilevati
- `POST /api/setup_action` - azioni del Kit Post-Installazione (`backup_path` configurabile per `restore_env`)

## Sicurezza

Il container gira con `privileged: true` e monta `/var/run/docker.sock`, `/sys`, `/DATA` e `/media` per poter leggere sensori, dischi e container e per eseguire rsync/smartctl/azioni sull'host: installalo solo su una rete fidata e imposta sempre `PANEL_PASS` nel file `.env` (se manca, all'avvio viene stampato un avviso nei log).

- Le richieste `POST` sono rifiutate se l'header `Origin` non coincide esattamente con l'`Host` della richiesta.
- I dati della Home sono incorporati nella pagina con escaping sicuro per `<script>` e i nomi cartella usati negli script Cron vengono sanitizzati.
- Il server HTTP applica un timeout di 30 secondi per connessione e limita download icone e body `POST`.

## Licenza e crediti

Progetto personale `malzanidiego-code/service_zima`.

- **Holger Kuehn (`chicohaager`) - progetti open source ZimaOS integrati o supportati:** si ringrazia Holger Kuehn per gli strumenti comunitari rilasciati sotto licenza MIT, richiamati come installer/task esterni senza redistribuzione del codice:
  - [Cron](https://github.com/chicohaager/cron)
  - [ZVM-Extra](https://github.com/chicohaager/ZVM-Extra)
  - [ZimaOS Module Manager](https://github.com/chicohaager/zimaos-module-manager)
- **Altre dipendenze scaricate al primo avvio:** [Czkawka CLI](https://github.com/qarmin/czkawka) (`qarmin/czkawka`) e [Dashboard Icons](https://github.com/homarr-labs/dashboard-icons) (`homarr-labs/dashboard-icons`).
