# DFS-X — Mini Distributed File System

Mini distributed file system dengan partisi hash dan replikasi, dibangun
untuk UAS Komputasi Paralel & Terdistribusi (Tema 5 — Cloud-based
Distributed File Storage). 1 master + 3 data node, REST, Docker Compose,
Kubernetes, dan monitoring Prometheus/Grafana.

## Topologi

```
                 +------------------+
                 |  client/dfsx.py  |  terminal: upload / download / list / delete / status / repair
                 +--------+---------+
                          | 1. minta /plan (penempatan chunk)
                          v
                 +------------------+  metadata: nama file -> daftar chunk
                 |  master (REST)   |  partisi hash SHA-256(nama:indeks) mod 3
                 |  :5000           |  heartbeat data node, metadata.json
                 +--------+---------+
                          | 2. client PUT chunk LANGSUNG ke data node
          +---------------+---------------+
          v               v               v
   datanode1 :5001  datanode2 :5002  datanode3 :5003
   (volume Docker /  (volume Docker /  (volume Docker /
    emptyDir K8s)     emptyDir K8s)     emptyDir K8s)
```

| Komponen | Peran | Port | Protokol |
|---|---|---|---|
| `client/dfsx.py` | CLI terminal (upload/download/list/delete/status/repair) | — | REST ke master + data node |
| `master` | Koordinator: `/plan`, `/commit`, metadata, heartbeat, `/repair`, `/metrics` | 5000 | REST (Flask) |
| `datanode1` | Simpan/baca/hapus chunk | 5001 | REST (Flask) |
| `datanode2` | Simpan/baca/hapus chunk | 5002 | REST (Flask) |
| `datanode3` | Simpan/baca/hapus chunk | 5003 | REST (Flask) |
| `prometheus` | Scrape `/metrics` tiap 15 dtk (namespace `monitoring`) | 9090 | HTTP |
| `grafana` | Dashboard "DFS-X Monitoring" (namespace `monitoring`) | 3000 | HTTP |

- **Partisi hash:** chunk `i` file `F` primernya node `SHA-256("F:i") mod 3`.
- **Replikasi:** default 2x — tiap chunk ada di node primer + node berikutnya
  (siklik). File tetap bisa di-download selama >= 1 replika tiap chunk
  masih hidup.
- **Alur upload:** client minta `/plan` ke master → PUT chunk langsung ke
  data node → POST `/commit` → master verifikasi (HEAD ke tiap chunk) lalu
  simpan metadata.
- **Alur download:** client tanya peta chunk ke master, ambil tiap chunk
  dari data node pertama yang masih hidup, rakit ulang sesuai urutan indeks.
- **Fault recovery:** `POST /repair` manual + watcher otomatis tiap 30 detik
  (bisa dimatikan `DFSX_AUTO_REPAIR=0`). Chunk yang replika hidupnya
  < target disalin dari replika yang masih hidup ke node hidup lain.
- **Monitoring:** master + tiap data node mengekspos `GET /metrics`
  (Prometheus). Metrik master: `dfsx_node_up{node}`, `dfsx_node_chunks{node}`,
  `dfsx_files_stored`, `dfsx_chunks_stored`, `dfsx_uploads_total`,
  `dfsx_downloads_total`, `dfsx_repairs_total`, `dfsx_chunks_repaired_total`.
  Metrik data node: `dfsx_datanode_chunks`, `dfsx_datanode_up`,
  `dfsx_chunk_puts_total`, `dfsx_chunk_gets_total`, `dfsx_chunk_deletes_total`.

## Dependensi

| Kebutuhan | Versi yang dipakai |
|---|---|
| Python | 3.12 (image `python:3.12-slim` di Docker/Kubernetes) |
| Flask | >= 3.0 (master + data node) |
| requests | >= 2.31 (master + client) |
| prometheus-client | >= 0.20 (master + data node, endpoint `/metrics`) |
| Docker Desktop | 4.100.1 (Docker 29.9.3, Compose v5.7.1, WSL 3.0.5.0) |
| Kubernetes | v1.36.1 (Docker Desktop, single-node), kubectl v1.36.1 |
| Prometheus | `prom/prometheus:latest` |
| Grafana | `grafana/grafana:latest` (v13.3.2) |
| Registry lokal | `registry:2` (container `dfsx-registry`, `localhost:5500`) |

File dependensi per komponen: `master/requirements.txt`,
`datanode/requirements.txt`, `client/requirements.txt`.

## Cara run

### Docker Compose (mode utama)

```bash
docker compose up --build -d
pip install -r client/requirements.txt
python client/dfsx.py status
python client/dfsx.py upload contoh.txt
python client/dfsx.py download contoh.txt -o contoh_unduh.txt
python client/dfsx.py list
python client/dfsx.py repair
```

- Kontainer: `dfsx-master` (5000), `dfsx-datanode1` (5001),
  `dfsx-datanode2` (5002), `dfsx-datanode3` (5003).
- **Pakai `http://127.0.0.1:5000`, BUKAN `localhost`** — `localhost` di Windows
  ~2 detik/request (IPv6), `127.0.0.1` ~0,025 detik.
- Hosts file Windows harus berisi `127.0.0.1 datanode1/2/3` — client butuh
  itu untuk resolve nama node Docker.

### Kubernetes (bonus)

```bash
kubectl apply -f k8s/
kubectl get pods -n dfsx        # tunggu 4 Pod Running
```

- Cluster: Docker Desktop Kubernetes, namespace `dfsx`, Service ClusterIP,
  volume data node `emptyDir`.
- **Registry lokal wajib:** containerd Kubernetes Docker Desktop TIDAK
  melihat image hasil `docker build`. Image DFS-X di-push ke registry
  lokal dengan tag `:v2` dan manifest memakai `imagePullPolicy: Always`:
  ```bash
  docker tag uas_kpt_dfs-x-master:latest localhost:5500/uas_kpt_dfs-x-master:v2
  docker tag uas_kpt_dfs-x-datanode1:latest localhost:5500/uas_kpt_dfs-x-datanode1:v2
  docker tag uas_kpt_dfs-x-datanode2:latest localhost:5500/uas_kpt_dfs-x-datanode2:v2
  docker tag uas_kpt_dfs-x-datanode3:latest localhost:5500/uas_kpt_dfs-x-datanode3:v2
  docker push localhost:5500/uas_kpt_dfs-x-master:v2
  docker push localhost:5500/uas_kpt_dfs-x-datanode1:v2
  docker push localhost:5500/uas_kpt_dfs-x-datanode2:v2
  docker push localhost:5500/uas_kpt_dfs-x-datanode3:v2
  ```
- Akses dari host lewat `kubectl port-forward` (5000–5003), atau jalankan
  Scheduled Task `DFSX_K8sForward` di laptop (sudah termasuk forward
  Prometheus 9090 + Grafana 3000).
- `kubectl apply -f k8s/` pertama bisa gagal `namespaces "dfsx" not found`
  karena namespace baru dibuat — jalankan `apply` sekali lagi.
- Detail lengkap: `k8s/README.md`.

### Tanpa Docker (tes cepat)

Alternatif: jalankan `start-dfsx.ps1` (PowerShell, di folder proyek) —
menyalakan keempat server sekaligus, membersihkan folder data, dan
mematikan proses lama di port 5000–5003. Catatan: script ini khusus
laptop ini — path proyek (`$base`) dan folder data (`$dataRoot`) hardcode
di dua baris atas, ubah dulu kalau dipakai di laptop lain.

Atau manual, 5 terminal, dari folder `dfs-x/` (`pip install -r requirements.txt` dulu):

```bash
# terminal 1-3: data node
PORT=5001 NODE_ID=node1 DATA_DIR=./data/dn1 python datanode/app.py
PORT=5002 NODE_ID=node2 DATA_DIR=./data/dn2 python datanode/app.py
PORT=5003 NODE_ID=node3 DATA_DIR=./data/dn3 python datanode/app.py
# terminal 4: master
MASTER_DATA_DIR=./data/master python master/app.py
# terminal 5: client
python client/dfsx.py status
```

### Monitoring (Prometheus + Grafana)

```bash
kubectl apply -f k8s/monitoring/   # namespace monitoring, Prometheus + Grafana
```

- Prometheus: http://localhost:9090 (menu Status → Targets, 4 target `up`).
- Grafana: http://localhost:3000, login demo `admin` / `admin123`.
  Dashboard **"DFS-X Monitoring"** ter-provision otomatis.
- Port-forward 9090/3000 sudah termasuk di Scheduled Task `DFSX_K8sForward`.

### Eksperimen (harness)

```bash
# eksperimen utama: 100 file x 512 KB = 50 MB, replikasi 2x, chunk 1 MB
python experiments/run_experiments.py --out-dir experiments/results-docker
# sapuan 9 konfigurasi (replikasi 1x/2x/3x x chunk 256 KB/1 MB/4 MB)
python experiments/run_experiments.py --sweep --out-dir experiments/results-docker-sweep
# grafik dari hasil run
python experiments/make_graphs.py --results-dir experiments/results-docker --out-dir experiments/results-docker/grafik
```

Hasil run tersimpan di `experiments/results-docker/` (mode Docker),
`experiments/results-docker-sweep/` (sweep), dan `experiments/results-k8s/`
(mode Kubernetes).
