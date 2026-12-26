# Service Zima (`v1.4.6`)

Dashboard web leggera, autonoma e reattiva per **ZimaOS / CasaOS / Docker**, progettata per il monitoraggio in tempo reale dei container, il controllo dei profili energetici della CPU con regolatore termico automatico, l'analisi dei dischi e la manutenzione del sistema.

---

## Funzionalità principali

* **Home & Telemetria Docker autonoma**:
  * Rilevamento automatico dei container attivi tramite `/var/run/docker.sock` (nessuna dipendenza da servizi esterni come Glances o Beszel).
  * Calcolo accurato dell'utilizzo **CPU relativo alla quota core assegnata** (`cpu_quota`) per singolo container e del carico totale rispetto ai core dell'host, con micro-barra visiva di stato (`bianco tenue < 90%`, `rosso >= 90%`).
  * Rilevamento automatico degli indirizzi Web UI dei container (`web_url`), badge aggiornamenti (`WUD`) e cache locale delle icone delle applicazioni in `stato/icons/`.
  * Barra inferiore di accesso rapido SSH/Web ai nodi della rete locale configurabile da interfaccia.
* **1. Profili CPU & Regolatore Termico Automatico**:
  * Cambio immediato dei profili energetici (`Eco`, `Balance`, `Performance`) tramite `intel_pstate` / `acpi-cpufreq` e controllo Turbo Boost / Power Limit (`PL1`/`PL2`).
  * **Regolatore Termico Automatico** basato sul sensore package CPU (`coretemp_package_id_0`, ignorando i sensori NVMe), con 3 fasce configurabili, isteresi minima di `4°C` e pausa automatica in caso di selezione manuale.
  * Controllo luminosità schermo integrato (per portatili/mini-PC riciclati come server).
* **2. Prepara Script & 3. Stato Dischi**:
  * Rilevamento dinamico dei volumi montati in `/DATA` e `/media` e stato SMART dei dischi (`smartctl`).
* **4. Report & 5. Cestini**:
  * Analisi occupazione spazio e pulizia sicura dei cestini di sistema.
* **6. Post-Installazione & Tuning**:
  * Ottimizzazioni mirate per nodi ZimaOS.
* **7. File Duplicati (Czkawka CLI)**:
  * Scansione e gestione file duplicati tramite `czkawka_cli` integrato con verifica checksum SHA-256.

---

## Installazione rapida (ZimaOS / Docker Compose)

1. Copia i file del progetto nella cartella `/DATA/AppData/service_zima`:
   ```bash
   mkdir -p /DATA/AppData/service_zima
   ```
   *(Assicurati che nella cartella siano presenti `app.py`, `storage.py`, `maintenance.py`, `czkawka_parser.py` e la sottocartella `templates/index.html`).*

2. Importa il file **`docker-compose.yml`** su ZimaOS (*App Store -> Importa*) oppure avvialo da terminale:
   ```bash
   cd /DATA/AppData/service_zima
   docker compose up -d
   ```

3. Apri il browser all'indirizzo:
   ```text
   http://<IP-DEL-SERVER>:8095
   ```

---

## Struttura del repository

* `app.py` — Backend web Python + API REST + polling Docker & regolatore termico.
* `templates/index.html` — Interfaccia utente single-page compatta e reattiva.
* `storage.py` — Rilevamento volumi, spazio disco e stato SMART.
* `maintenance.py` — Utility di manutenzione e gestione processi background.
* `czkawka_parser.py` — Parser output per scansione file duplicati.
* `docker-compose.yml` — Configurazione container compatibile con ZimaOS / CasaOS (porta `8095`).
* `NOTE_REVISIONE.md` — Storico dettagliato delle versioni e delle modifiche.
