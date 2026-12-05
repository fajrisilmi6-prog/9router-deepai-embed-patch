# 9Router DeepAI Embed Patch

Memasang lane DeepAI Code ke dalam aplikasi 9Router sebagai mount internal
`/deepai/` di proses dan port 9Router yang sama (default 20128). Tidak ada
proses, port, atau aplikasi terpisah. Di dalam modal **Add API Key** provider
deepai, lane key DeepAI juga diterima langsung (selain gateway key `sk-` yang
sudah ada), dan menu provider deepai menampilkan link “Get API Key” ke
https://api.deepai.org/daily-time-sync/user/ tempat lane key diambil setelah
login Google/Apple di https://deepai.org.

## Apa yang selamat saat update 9Router, apa yang hilang

Update npm (`npm install -g 9router@...`) mengganti seluruh folder paket
`…/node_modules/9router`. Isi folder itulah yang hilang; data di luar folder
itu selamat.

Selamat (di luar folder paket, tidak tersentuh update):

- `~/.9router/db/data.sqlite` — semua provider node/connection/combo/setting,
  termasuk node deepai yang baseUrl-nya sudah menunjuk mount internal
  `http://127.0.0.1:20128/deepai/v1`.
- `~/.9router/deepai/deepai.db` — tabel accounts (lane key per akun) dan
  api_keys (gateway key). Akun dan gateway key tetap berlaku setelah patch
  dipasang ulang, tidak perlu seed ulang.
- `~/.9router/deepai/pricing.json`, `~/.9router/deepai-gateway-key.txt`.
- `/etc/systemd/system/9router.service` (unit systemd tidak dipegang npm).
- Repo patcher ini dan repo Copilot Fusion di GitHub.

Hilang (di dalam folder paket, harus dipasang ulang dengan patcher ini):

- `app/custom-server.js` — mount `/deepai/` kembali ke versi stok.
- `app/deepai/` — salinan bundle DeepAI beserta overlay auth lane-key.
- Chunk dashboard provider — link “Get API Key” hilang.
- Patch Copilot Fusion di chunk `5330.js` — pasang ulang dengan patcher
  terpisah: https://github.com/fajrisilmi6-prog/9router-copilot-fusion-patch

Selama patch belum dipasang ulang, request ke `/deepai/v1` akan dijawab 404
oleh 9Router stok. Itu bukan kerusakan data; cukup jalankan patcher lalu
restart 9Router.

## Pasang ulang setelah update (mesin sendiri)

    sudo systemctl stop 9router.service
    npm install -g 9router@latest
    git clone https://github.com/fajrisilmi6-prog/9router-deepai-embed-patch.git
    cd 9router-deepai-embed-patch
    python3 patch_deepai_embed.py --check-only   # laporan: apa yang hilang
    python3 patch_deepai_embed.py                # pasang ulang
    python3 ~/9router-copilot-fusion-patch/patch_copilot_fusion.py   # bila memakai Copilot Fusion
    sudo systemctl start 9router.service
    curl -s http://127.0.0.1:20128/deepai/healthz

Patcher butuh sumber bundle di `~/deepai-gateway` (clone
https://github.com/lavabyte/deepai-gateway) secara default; bisa diarahkan
dengan `--source`. Setelah restart, hard refresh halaman provider deepai
(Ctrl+Shift+R) karena nama file chunk tidak berubah tetapi isinya berubah.

## Pasang di mesin teman (fleksibel)

Prasyarat: Node.js >= 20.18.1 (22+ disarankan, untuk `node:sqlite`),
9Router sudah terinstall dan pernah dijalankan sekali (membuat
`~/.9router/db/data.sqlite`), dan lane key DeepAI dalam file mode 0600
(berisi hanya `userprofile.api_key`).

    git clone https://github.com/lavabyte/deepai-gateway.git ~/deepai-gateway
    (cd ~/deepai-gateway && npm install)
    git clone https://github.com/fajrisilmi6-prog/9router-deepai-embed-patch.git
    cd 9router-deepai-embed-patch
    python3 patch_deepai_embed.py --username <label-akun> --lane-key-file ~/deepai-code-key.txt
    sudo systemctl restart 9router.service

Perintah di atas: memasang bundle + mount, membuat DB embedded bila belum ada,
mendaftarkan akun, membuat gateway key `sk-` (plaintext hanya ditulis ke
`~/.9router/deepai-gateway-key.txt` mode 0600, tidak dicetak), dan mendaftarkan
provider node + connection di DB 9Router. Sesudah restart, model tampil sebagai
`<prefix>/*` (default `deepai/*`).

Opsi:

- `--prefix NAME` — nama/prefix provider (default `deepai`).
- `--node-id ID` — default `openai-compatible-chat-<prefix>-9router`.
- `--port 20128` — port 9Router tempat mount hidup.
- `--app-dir PATH` — folder `app` paket 9Router (auto-detect secara default).
- `--source PATH` — checkout deepai-gateway sumber bundle.
- `--username NAME` — label akun; bila kosong dipakai `user-<hash8 lane key>`
  seperti gateway aslinya saat username tidak diketahui.
- `--force` — salin ulang seluruh bundle. `--skip-ui` melewati patch link
  dashboard. `--skip-db` melewati langkah DB. `--check-only` hanya melapor.

Tambah akun lagi belakangan: jalankan patcher dengan `--lane-key-file` dan
`--username` akun baru. Di UI, lane key juga bisa langsung ditempel di modal
Add API Key provider deepai — auth overlay akan menerimanya, dan lane key baru
yang valid akan dibuatkan akun otomatis setelah lolos katalog DeepAI.

## Aturan fleksibel versi (berlaku untuk patcher ini dan patcher Fusion)

Repo ini **terpisah** dari patcher Copilot Fusion:
https://github.com/fajrisilmi6-prog/9router-copilot-fusion-patch —
keduanya boleh dijalankan bergantian dalam urutan apa pun, lalu 9Router
dihidupkan sekali. Aturan main kedua patcher sama:

1. **Tidak dipin ke nama file hash.** Chunk dashboard ditemukan dari isi
   (konstruksi objek provider), bukan dari nama `page-<hash>.js`; nama lama
   hanya fast-path. Bundle DeepAI sendiri disalin utuh dari checkout sumber,
   jadi inti mount tidak bergantung pada chunk sama sekali.
2. **Versi dideteksi dan dilaporkan, tidak digate.** `--check-only` mencetak
   versi 9Router hasil deteksi `package.json` dan status tiap komponen.
3. **Tulis hanya bila anchor terverifikasi.** Setiap edit wajib cocok,
   file asli dibackup sebagai `<file>.pre-deepai.bak` dulu, hasil dicek
   sintaks, dan file dikembalikan bila cek gagal.
4. **Degradasi per-fitur, bukan gagal total.** Link UI adalah fitur opsional:
   bila anchor chunk berubah di versi baru, langkah itu dilewati dengan
   warning dan mount inti + auth lane-key tetap terpasang. Anchor inti
   `custom-server.js` punya beberapa bentuk fallback; bila semuanya tidak
   ada, patcher berhenti dengan laporan anchor mana yang hilang.
5. **Idempoten.** Menjalankan ulang patcher yang sudah terpasang adalah
   no-op yang melaporkan `ALL APPLIED`.
6. **Parameter di atas hardcode.** `--app-dir`, `--source`, `--prefix`,
   `--node-id`, `--port`, `--username`, `--lane-key-file` semuanya opsi CLI;
   tidak ada secret di repo.
7. **Data di luar folder paket adalah sumber kebenaran.** Update npm hanya
   mengganti folder aplikasi; `~/.9router/**` (DB 9Router, DB embedded,
   gateway key) selamat. Setelah update: jalankan `--check-only` kedua
   patcher, pasang yang hilang, lalu restart 9Router sekali.

## Rollback

Patcher menyimpan salinan asli file yang diubah sebagai
`<file>.pre-deepai.bak` di samping target. Untuk rollback manual: stop
9Router, kembalikan file-file itu, hapus folder `app/deepai/`, lalu arahkan
baseUrl node deepai kembali ke upstream lama atau hapus node deepai dari UI.
DB embedded di `~/.9router/deepai/` tidak berubah oleh rollback dan boleh
dibiarkan.

## Keamanan

Tidak ada secret di repo ini. Lane key hanya boleh berada di file 0600 lokal
dan di DB embedded (0600). Gateway key plaintext hanya ditulis patcher ke
`~/.9router/deepai-gateway-key.txt` (0600). Jangan pernah commit file key,
file DB, atau `.env`.

## Atribusi

Bundle DeepAI berasal dari proyek https://github.com/lavabyte/deepai-gateway
(lisensi MIT, lihat NOTICE). File di `overlay/` adalah turunan dari proyek
tersebut dengan tambahan penerimaan lane-key langsung. Patcher mount dan
perubahan UI adalah karya lokal untuk instalasi 9Router.
