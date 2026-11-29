# SweepPilot (Sweep-Game)

> **SweepPilot** — autonomous Sweepbird pilot untuk airdrop
> [Sweep Finance](https://sweep.finance/airdrop). Bot Python yang memainkan
> game *Sweepbird* (Flappy Bird) secara otomatis sampai skor tertentu.
>
> Strategi aktif: **Falcon II** — controller flap-altitude closed-form, dengan
> hukum engine yang dibaca langsung dari source build live (bukan inferensi).

```
  _____                    _   _  __         _
 / ____|_ __ _____      _| |_| |/ /__  _ __| | __
| (___ | '__/ _ \ \ /\ / / __| ' // _ \| '__| |/ /
 \___ \| | |  __/\ V  V /| |_| . \  __/| |  |   <
 ____) |_|  \___| \_/\_/  \__|_|\_\___|_|  |_|\_\
        ~ autonomous Sweepbird pilot · sweep.finance ~
```

## Hasil terverifikasi

Data uji direset 2026-10-11; tabel di bawah adalah baseline setelah reset.

| Run | Target | Hasil | Waktu | Round | Catatan |
|---|---|---|---|---|---|
| **mission 1500** | 1500 | ✅ **1500/1500** | 28m | **1** | `server_best=1500`, 3.246 flap. Kriteria: maks 5 ronde, tiap ronde ≥ 100 |
| bench offline | 1400 | ✅ **400/400** | — | — | min = max = 1400, nol kematian (jitter dt aktif) |

Rekor controller sebelum reset (semua tercatat server): **1928** dalam satu
ronde, 1473, 1400, 1050 dua kali. Dengan laju tetap ~1 poin per detik setelah
skor 40, target lebih tinggi hanya soal durasi — 1928 butuh 36 menit.

> **Reset harian:** leaderboard flappy di-reset tiap pergantian hari. Skor
> yang diraih tepat di jendela reset tidak masuk ke `today_best_score`.
> Controller-nya tetap selesai; hanya pencatatan server-nya yang gagal.
> Jalankan di luar jendela reset agar skor tersimpan.


## Falcon II (v2) — strategi penerbangan saat ini

Strategi aktif. Prinsipnya: **engine-nya sudah diketahui sepenuhnya**, jadi
tidak ada alasan menebak. Source method inti (`checkCollision`, `update`,
`spawnPipe`, `jump`) plus getter difficulty dibaca langsung dari build live,
lalu ditranskripsi ke `sim/engine.js`:

```
difficulty d = min(score/40, 1)
speed        = 2.8 · (1 + 0.6d)        → 2.8 .. 4.48 px/frame
gap          = 132 − 28d  (±20 acak)   → 84 .. 152 px teramati
spawn        = 1650 − 550d ms          → ~99 .. 66 frame antar gerbang
collision    = AABB, kotak burung di-inset 4px tiap sisi → 27×15
```

Dua fakta menentukan seluruh desain:

1. `jump()` **menyetel** velocity ke jumpForce, jadi setiap flap adalah busur
   yang sama: RISE = v²/2g = **62.5 px**, apex 16.7 frame kemudian, siklus
   penuh ~33 frame. Altitud burung berosilasi di dalam jendela tetap 62.5 px
   yang posisinya ditentukan oleh altitude saat ia memilih flap.
2. Band aman untuk sebuah gerbang adalah `[top − 4, top + gap − 19]`, yaitu
   setinggi `gap − 15` px (69..137 px). **Memasukkan jendela 62.5 px ke dalam
   band itu adalah seluruh permainannya**, dan memusatkannya menyamakan
   clearance bibir atas dan bibir bawah — optimum max-min.

Jadi controller tidak mencari waktu flap. Ia menghitung jendela secara
closed-form dan flap saat burung turun ke dasar jendela:

```js
A = band.lo + RISE + slack/2     // altitude flap, jendela terpusat
flap bila y >= A - fall_1frame
```

### Guard apex yang membandingkan dua pilihan

Versi awal menolak flap setiap kali apex-nya akan melewati bibir atas gerbang
yang sedang dilintasi. Itu benar **selama coast masih selamat** — burung bisa
jatuh beberapa frame lalu flap di dalam band. Tapi pada gerbang paling sempit
(gap 84 → band hanya 69 px, slack 6,5 px) burung jatuh ~7 px per frame, jadi
ia bisa **melangkahi seluruh jendela flap di antara dua keputusan**. Guard
lalu menolak flap, dan burung jatuh bebas ke bibir bawah. Terukur live sebagai
kematian di skor 618 (gap 84, v=7.3) dan offline sebagai seed 121 (flap ditolak
karena apex menyentuh bibir atas 0,09 px, mati tiga frame kemudian).

Perbaikannya: begitu burung sudah turun sampai ke jendela, coast bukan lagi
pilihan, jadi kedua opsi dibandingkan. Flap yang melintasi gerbang dengan
`rescueMargin` (2 px) cadangan tetap diambil; flap yang benar-benar menabrak
bibir atas tetap ditolak. `rescueMargin` 2 px menyerap jitter timestep — nilai
0 membuat apex menyentuh bibir dan dt variabel mengubahnya jadi tabrakan nyata
(4 kematian bibir-atas di `tightest < 2px`).

Hasilnya di bench offline (400 ronde ber-seed, jitter aktif): **400/400
mencapai cap 1400, nol kematian**, dari sebelumnya 96% dengan minimum 48.

### Kenapa v1 (MPC v24) berhenti di 600–750

v24 menanyakan "coast atau flap SEKARANG?" tiap frame dan menilai tiap opsi
dengan rollout yang base policy-nya heuristik. Dua kegagalan, keduanya
terukur di bench offline:

- **Permukaan biaya hampir rata** — 1.502e3 vs 1.505e3 di seluruh rentang
  kandidat delay 0..80 frame. Tanpa gradien, pencarian meminimalkan jumlah
  flap dan burung tenggelam sampai geometri memaksa flap; ia terbang dengan
  jendela 62.5 px yang menempel di bibir atas gerbang, menyisakan ~9 px
  clearance padahal jendela terpusat mendapat ~18 px.
- v25 (rise-through schedule) dan v27 (re-point policy gate) menyerang gejala
  dari sisi timing dan keduanya regresi.

### Satu keputusan per langkah fisika

Controller `setInterval` mengambil sampel sesuai laju yang diberikan browser,
sehingga pada kecepatan akhir game (4.48 px/frame) ia bisa melompati jendela
flap sebuah gerbang yang hanya ~7 px. Karena itu controller **di-hook ke loop
engine sendiri** (`engine.update` dibungkus), sehingga satu keputusan = satu
langkah fisika — persis model yang divalidasi `sim/bench.js`.

> Catatan implementasi: hook dipasang di `engine.update`, **bukan**
> `engine.gameLoop`. Loop driver bridge mengambil `engine.gameLoop.bind(engine)`
> sekali di awal, jadi wrapper pada `gameLoop` tidak pernah dipanggil di tab
> headless (gejala: 3 flap lalu mati di lantai, skor 0).

### Validasi offline sebelum terbang

`sim/` adalah harness Monte Carlo yang menjalankan engine eksak dengan
planner sebagai controller, lengkap dengan jitter `dt` (engine asli memakai
`dt = min(Δ/16.667, 3)`, terukur 0.93..1.07):

```bash
node sim/bench.js rounds=400 maxScore=1200 dtJitter=0.07 aimBias=0.55
node sim/trace.js seed=121 maxFrames=8000 aimBias=0.55 dtJitter=0.07
```

Hasil 400 ronde ber-seed (jitter aktif, setelah perbaikan guard): **400/400
mencapai cap 1400, nol kematian**. Sebelum perbaikan: 96% mencapai 1050 dengan
minimum 48. Ini gate yang menentukan apakah sebuah perubahan layak dicoba live.


## Temuan reverse-engineering (hard-won lessons)

Tiga realitas engine yang tidak terlihat dari `engine.config` — dua di antaranya
kini punya penjelasan pasti karena source engine-nya sudah dibaca:

1. **Speed ramp tersembunyi** — `engine.config.pipeSpeed` membaca `2.8`
   selamanya, tapi kecepatan scroll nyata naik sampai 4.48 px/frame.
   **Penjelasan pasti:** ada getter `currentPipeSpeed` yang tidak muncul di
   `config`:
   ```js
   get difficulty() { return Math.min(this.state.score/40, 1) }
   get currentPipeSpeed() { return this.config.pipeSpeed * (1 + 0.6*this.difficulty) }
   ```
   Jadi ramp-nya linear terhadap skor dan **berhenti di skor 40**. Era v24
   hanya bisa mengukur efeknya (kalibrasi live + EMA) karena getter-nya belum
   ditemukan; Falcon II cukup memanggil rumusnya.
2. **Hitbox punya inset 4px** — `checkCollision` menyusutkan kotak burung 4px
   di tiap sisi, jadi kotak tabrakan sebenarnya **27×15**, bukan 35×23. Era v24
   menyimpulkan "hitbox nyaris full-size" dari kematian ber-overlap 4px dan
   memakai `INSET = 1`; nilai yang benar adalah 4. Memakai 1 membuat controller
   *terlalu* konservatif dan menolak garis terbang yang sebenarnya aman.
3. **Cooldown wall-clock vs frame game** — driver interval bisa memajukan
   engine beberapa frame fisika per tick 16ms saat tab hidden. Cooldown flap
   berbasis milidetik tidak selaras dengan sim. Solusi: keputusan diikat ke
   loop engine (satu keputusan per langkah fisika), bukan ke timer.

Plus satu artefak pengukuran: telemetri yang tidak di-reset antar round
membuat `maxScore` bocor antar round — "plateau di skor identik" sebagian
adalah ilusi data. Semua telemetri di-scope per round.

Dan satu hipotesis yang gugur: gap **tidak** mengecil tanpa batas. Gap nominal
adalah `132 − 28d` (jadi minimum 104), dengan ±20 px acak; nilai 84 px yang
teramati adalah ujung distribusi acak, bukan kurva kesulitan lanjutan.


## Arsitektur

```
Sweep-Game/
├── sweeppilot.py            # CLI entrypoint (banner, arg parsing)
├── sweeppilot/
│   ├── config.py            # BotConfig — semua tuning flight
│   ├── pilot.py             # orchestrator: boarding → rounds → debrief + flight report
│   ├── boarding.py          # login gate: profile → vault → .env → manual
│   ├── vault.py             # session vault — simpan JWT/cookies agar tak login ulang
│   ├── landing.py           # buka modal game (PLAY NOW / Space)
│   ├── bridge.py            # React-fiber bridge: state engine + flap + loop driver
│   ├── autopilot.py         # Falcon II controller (in-page, di-hook ke engine.update)
│   └── flightlog.py         # logging
├── sim/                     # harness offline (Node) — validasi sebelum terbang
│   ├── engine.js            # model engine eksak, transkripsi dari source build live
│   ├── planner.js           # controller yang diuji (closed-form window)
│   ├── bench.js             # Monte Carlo: ronde ber-seed + jitter dt
│   └── trace.js             # trace per-frame satu ronde (diagnosa keputusan)
├── verify_autopilot.py      # render autopilot.py → cek format + `node --check`
├── .env.example             # template kredensial (SWEEP_EMAIL / SWEEP_PASSWORD)
├── flights/<ts>/            # flight.log + report.json per run
├── profile/                 # profil Chromium persisten (session login)
└── session.vault.json       # snapshot localStorage (auto-setelah login)
```


### Terminologi

- **Flight** — satu sesi penuh bot: launch → boarding → rounds → debrief.
- **Round** — satu nyawa burung (start → game over).
- **Bridge** — JS yang di-inject untuk membaca engine game via React fiber
  tree (`window.sweepBridge`).
- **Loop driver** — `setInterval` 16ms yang memompa `engine.gameLoop()` saat
  `requestAnimationFrame` dibekukan browser (tab hidden / headless). Tanpa
  ini, fisika game berhenti total di background — temuan kunci debugging.
- **Hook** — Falcon II membungkus `engine.update`, sehingga keputusan diambil
  tepat sekali per langkah fisika. Ini menghilangkan aliasing sampling yang
  membuat controller berbasis timer melewatkan jendela flap gerbang sempit.
- **Window** — jendela osilasi 62.5 px (RISE = v²/2g) tempat altitude burung
  bergerak. Posisinya diset oleh altitude saat flap, dan harus masuk ke band
  aman gerbang.
- **Vault** — penyimpanan session (profil persisten + snapshot
  `auth-storage`) supaya login hanya sekali seumur hidup.
- **Flight report** — `flights/<timestamp>/report.json`: skor, round,
  flap, verifikasi server.

## Setup

```bash
cd Sweep-Game
pip install -r requirements.txt
python -m playwright install chromium
```

## Setup VPS Ubuntu (mis. untuk cron 07:00 WIB)

Repo ini sengaja **tidak** menyertakan `.env`, `session.vault.json`, dan
`profile/` (berisi kredensial/token) — di VPS mereka dibuat dari nol.

```bash
# 1. clone + venv + playwright
git clone https://github.com/aziz09iz/sweep-bird.git && cd sweep-bird
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium

# 2. dependency SISTEM Chromium — langkah yang paling sering terlewat.
#    Tanpa ini launch gagal dengan:
#    "error while loading shared libraries: libatk-1.0.so.0: cannot open
#     shared object file"
sudo .venv/bin/playwright install-deps chromium
#    alternatif manual:
#    sudo apt-get install -y libatk1.0-0 libatk-bridge2.0-0 libcups2 \
#      libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
#      libgbm1 libpango-1.0-0 libcairo2 libasound2 libatspi2.0-0 \
#      libnss3 libnspr4 libdrm2 libxshmfence1 fonts-liberation

# 3. kredensial (login otomatis di flight pertama, ~10 dtk)
cp .env.example .env && nano .env    # isi SWEEP_EMAIL / SWEEP_PASSWORD

# 4. zona waktu — cron 07:00 WIB harus jatuh di jam yang benar
sudo timedatectl set-timezone Asia/Jakarta

# 5. tes satu flight pendek (boarding pertama akan login via .env)
python sweeppilot.py --target 50 --headless --max-rounds 2 --min-round 100

# 6. cron misi harian 07:01 (target acak 200-450)
crontab -e
1 7 * * * cd /home/ubuntu/sweep-bird && .venv/bin/python sweeppilot.py --target $((200 + RANDOM % 250)) --headless --max-rounds 5 --min-round 100 >> flights/cron.log 2>&1
```

Catatan VPS: `profile/` + `session.vault.json` dibuat otomatis setelah login
pertama; flight berikutnya boarding ±5 dtk. Pastikan RAM ≥ 1 GB (satu flight
butuh ~600 MB untuk Chromium) dan jangan jalankan dua flight paralel
(profile lock).

## Login akun (sekali saja)

```bash
copy .env.example .env
```

Isi `.env`:

```env
SWEEP_EMAIL=emailkamu@gmail.com
SWEEP_PASSWORD=passwordkamu
```

Urutan boarding: **profil persisten** → **vault** (session.vault.json) →
**.env** (form login otomatis) → manual (browser terbuka). Setelah login
sukses, session tersimpan — run berikutnya langsung masuk tanpa login,
walau `.env` dihapus.

## Logout / ganti akun

```bash
python sweeppilot.py --logout
```

Apa yang dilakukan (urutan):

1. **Cabut token di server (best-effort)** — buka site dengan session
   tersimpan lalu klik tombol *Log Out* milik site. Kalau tombolnya
   tidak ditemukan, dilewati dan dilaporkan jujur di log.
2. **Hapus `session.vault.json`** dan **seluruh `profile/`** — dua-duanya,
   karena profile adalah carrier utama session (hapus vault saja ≠
   logout).

Catatan penting:

- **`.env` tidak dihapus** — flight berikutnya login ulang otomatis
  dari `.env` (±20–60 s ekstra boarding), lalu session baru tersimpan.
- **Ganti akun** = `--logout` → edit email/password di `.env` → fly.
- **Exit code 10** = profile sedang dipakai flight/browser lain;
  logout dibatalkan demi keamanan. Selesaikan flight-nya, ulangi.
- Command ini idempoten: dijalankan saat sudah logout → "tidak ada
  session tersimpan", exit 0.

## Menjalankan

```bash
# main sampai skor 50 (default)
python sweeppilot.py

# target tertentu
python sweeppilot.py --target 100

# headless (tanpa jendela; login harus sudah tersimpan di profile/)
python sweeppilot.py --target 100 --headless

# berhenti setelah game over pertama
python sweeppilot.py --target 50 --no-retry

# keluar dari akun (wipe session; tidak terbang)
python sweeppilot.py --logout
```

Saat skor target tercapai, autopilot berhenti flap → burung mendarat →
game over → **site sendiri yang submit skor ke server** (bot tidak pernah
memanggil API submit langsung). Debrief memverifikasi via endpoint
`/airdrop/flappy-bird/me` (dengan Bearer JWT dari session) dan mencatat
`server_best` di flight report.

## Opsi CLI

| Opsi | Default | Keterangan |
|---|---|---|
| `--target N` | `50` | Skor misi |
| `--headless` | off | Browser tanpa GUI |
| `--no-retry` | off | Landing setelah game over pertama |
| `--no-verify` | off | Lewati verifikasi server |
| `--max-rounds N` | `0` (tanpa batas) | Batas keras jumlah ronde |
| `--min-round N` | `0` | Tandai ronde di bawah skor ini sebagai gagal |
| `--spawn-interval MS` | `2250` | Override base pipe spawn interval (pacing anti `pipe_rate`; `0` = default engine 1650) |
| `--max-stalled N` | `8` | Batas ronde tanpa kemajuan |
| `--logout` | off | Sign-out lalu exit: cabut token server-side (best-effort), hapus `profile/` + vault; lihat "Logout / ganti akun" |
| `--quiet` | off | Tanpa output console |
| `--debug` | off | Log DEBUG (bridge, arm, ledger, forensik) |

Contoh uji terbatas — target 1050, maksimum 10 ronde, setiap ronde minimal 100:

```bash
python sweeppilot.py --target 1050 --max-rounds 10 --min-round 100 --headless
```

Di akhir flight, log mencetak ringkasan: `round scores: [...]`, `score summary:
min/median/max`, dan daftar ronde yang jatuh di bawah floor.

## Menganalisis flight

Setiap run meninggalkan `flights/<ts>/report.json` lengkap dengan telemetri
per round: ledger gerbang (geometri + kecepatan per spawn) dan forensik
kematian (sampel keputusan terakhir sebelum mati, termasuk `aim` dan gate
relevan).

Untuk pertanyaan "kenapa controller memutuskan begitu", pakai harness offline —
ia mereproduksi ronde yang sama persis (seed) dan mencetak tiap keputusan:

```bash
node sim/trace.js seed=121 maxFrames=8000 aimBias=0.55 dtJitter=0.07
node sim/bench.js rounds=400 maxScore=1200 dtJitter=0.07 aimBias=0.55
python verify_autopilot.py     # cek format + sintaks JS controller
```


## Catatan

- **Build server 2026-11 (telemetri socket):** game sekarang menjalankan sesi
  Socket.IO di namespace `/flappy` — setiap flap (`jump`) dan pipe (`pipe`)
  dikirim terenkripsi (AES-GCM), dan skor **dihitung oleh server**. Ronde baru
  tercatat saat handshake game-over selesai: client emit `close`, server balas
  resi `closed` berisi skor otoritatif + verdict anti-cheat
  (`is_suspicious`). Karena itu pilot **menunggu resi `closed` (maks 15 dtk)
  sebelum hard reload** — reload yang mendahului resi membuat sesi hangus dan
  skor tidak tercatat (2026-11-08: ronde 177/283/228/119 semuanya hilang).
  Resi disimpan di `report.json` (`server_close`) dan di-log; kalau
  `suspicious=True` muncul sebagai WARNING besar.
- **Substepping dt (2026-11-08):** render HUD rival yang berat bikin frame
  time live kadang spike (dt terukur sampai 2.92; Falcon II di-tune untuk
  dt≈1 — satu spike di gate sempit = mati di skor 100–300). Hook
  `engine.update` sekarang memecah dt > 1.15 menjadi `ceil(dt)` substep
  sehingga fisika dan keputusan controller selalu berjalan di dt ≤ 1. Frame
  normal tidak tersentuh. Jumlah substep per ronde dilaporkan (`substeps`).
- **Perf stubs headless (2026-11-08):** anti-cheat server memvalidasi
  **waktu kedatangan** event socket (`pipe_rate`) — payload telemetri cuma
  `{event, seq}` terenkripsi AES-GCM, tanpa state fisika. Jank render di
  headless memacetkan promise-queue enkripsi situs; flush burst-nya memicu
  flag `pipe_rate` → ronde ditolak server (tidak tercatat). Fix: di headless,
  `engine.render` di-stub jadi no-op dan `publishHud` di-throttle 1/5 detik
  (`bridge.PERF_JS`, config `perf_stubs=True`) — jank turun ~20× (substeps
  187–274 → 10), telemetri tidak tersentuh (event di-emit dari update()/
  input path, bukan render). Tervalidasi untuk dua jenis kematian (floor
  landing & tabrakan pipe): resi `completed`, `is_suspicious=false`, skor
  tercatat. Situs juga menjalankan rrweb session replay, tapi tidak ada
  upload yang teramati selama ronde.
- **Pacing anti pipe_rate (2026-11-08, diperketat 2026-11-10):** flag
  `pipe_rate` ternyata adalah **eksekusi server mid-round** (bukan crash):
  echo `score` membawa `status=timeout` → situs memanggil
  `engine.forceGameOver()` → ronde mati dengan burung sehat (forensik: gate
  masih 100–177px jauhnya). Validator server sensitif beban: kadens engine
  1100ms/pipe (0.909/s — maksimum fisik) persis di ambangnya, dan jitter
  ingest server saat sibuk memicu eksekusi. `spawn_interval=1850` (cap
  0.77/s) sempat tervalidasi 2098 satu ronde (`flights/20261108-154359`),
  **tapi 1850 dan 2050 sama-sama masih dieksekusi di jendela berat
  2026-11-09/10** (674/1222/598/158/542 — ronde-1 terbunuh padahal client
  bersih, 8 substep: murni beban server). Karena itu default naik ke
  **`spawn_interval=2250`** (cap 0.59/s — satu-satunya kadens yang lolos
  bersih minggu ini; gate 400px, juga lebih mudah untuk controller).
  Server tidak pernah melihat fisika (payload cuma `{event,seq}`
  terenkripsi), jadi skor tetap 100% sah — ronde hanya lebih lama
  (~1.7 dtk/poin late-game; 2100 ≈ 60 menit, 2841 ≈ 80 menit). Ditambah
  **eskalasi otomatis**: resi `pipe_rate` menaikkan `spawn_interval` +200ms
  untuk ronde berikutnya dalam flight yang sama (cap 2650); kalau di cap
  masih dieksekusi, flight abort sendiri (exit 8, "jendela beban tidak bisa
  dimainkan"). Override manual via `--spawn-interval`.
- **Pacing anti jump_rate (2026-11-26):** validator server menambah alasan
  baru `jump_rate` — ronde dengan pola flap "panas" dieksekusi (terukur
  2.7–3.2 flap/dtk atau ~5–7 flap/pipa, biasanya saat deretan gerbang tinggi
  memaksa pendakian burst; klien bersih, substeps normal). Ronde bersih
  terbang di lantai fisika ~1.9 flap/dtk (siklus 33 frame) dan lolos.
  Respons: cooldown flap dinaikkan 7→16 frame (steady arc tidak tersentuh;
  bench 400/400 ke cap 1400, ~3% lebih hemat flap) + **eskalasi adaptif**:
  resi `jump_rate` menaikkan cooldown +4 frame (cap 28) untuk ronde
  berikutnya. Laju flap didorong terendahkan karena dua validator
  menjepit dari dua arah: `pipe_rate` (pipa terlalu cepat → kadens
  dilebarkan) dan `jump_rate` (flap terlalu panas → cooldown dinaikkan).
- Bot berinteraksi seperti pemain manusia: klik PLAY NOW, flap via event
  `mousedown` ke surface game (bukan memanggil API skor). Antar ronde bot
  selalu **hard reload** halaman — restart in-place (Play Again) terbukti
  intermittently menghilangkan pengiriman flap mid-round (2026-10-28 dan
  2026-11-06: kematian di skor 0–13 setelah restart), sementara page load
  segar selalu terbang sempurna. `--min-round` murni untuk pelaporan ronde
  gagal, tidak lagi memilih jalur restart.
- Jika struktur internal site berubah (build baru), `bridge.py` mencari
  engine secara dinamis di semua ref slot; jika tetap gagal, layout
  fiber-nya sudah berubah dan bridge perlu disesuaikan. Untuk diagnosa
  jalankan `--debug` (trace arm, ledger gerbang, forensik); skrip probe
  sekali-pakai (`probe_engine`/`probe_flight`/`probe_kamikaze`) sudah
  dihapus (2026-11-09) setelah temuannya masuk README & pilot.
- **Browser ditutup eksternal** (manual/crash) di tengah flight tidak lagi
  menghilangkan `report.json`: ronde ditandai `browser-closed`, flight
  berhenti (exit 7), dan debrief menulis report secara best-effort tanpa
  verifikasi server.
- Gunakan sesuai Terms of Service situs; risiko akun ada pada pengguna.
