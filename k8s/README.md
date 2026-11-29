# DFS-X di Kubernetes (Docker Desktop, single-node)

Bonus +5% rubrik UAS. Arsitektur sama dengan Docker Compose: 1 master +
3 data node, hanya orkestrasinya pindah ke Kubernetes.

## Prasyarat

1. Docker Desktop jalan, WSL terpasang.
2. **Kubernetes diaktifkan di Docker Desktop** (hanya bisa dari GUI):
   buka Docker Desktop → Settings (ikon gir) → Kubernetes → centang
   **Enable Kubernetes** → Apply & Restart. Docker Desktop akan mengunduh
   image Kubernetes (ratusan MB) dan menyalakan cluster single-node.
   Tunggu sampai pojok kiri bawah Docker Desktop menunjukkan Kubernetes
   hijau/running, lalu cek dari terminal:
   ```bash
   kubectl cluster-info
   kubectl get nodes
   ```
3. Image DFS-X harus tersedia lewat **registry lokal** (sudah disiapkan
   30 Nov 2026): containerd Kubernetes Docker Desktop TIDAK melihat image
   hasil `docker build` (pod gagal `ErrImageNeverPull` dengan
   `imagePullPolicy: Never`). Solusinya: registry lokal `registry:2`
   jalan sebagai container `dfsx-registry` di `localhost:5500`, keempat
   image di-tag `localhost:5500/uas_kpt_dfs-x-...:v2` dan di-push ke
   sana; manifest memakai image itu dengan `imagePullPolicy: Always`
   (tag `:v2` berisi kode monitoring `/metrics`; tag `:latest` adalah
   versi awal tanpa monitoring).
   Kalau registry belum jalan, jalankan dulu (di sesi interaktif, mis.
   lewat Scheduled Task):
   ```powershell
   docker run -d -p 5500:5000 --restart=always --name dfsx-registry registry:2
   docker tag uas_kpt_dfs-x-master:latest localhost:5500/uas_kpt_dfs-x-master:v2
   docker tag uas_kpt_dfs-x-datanode1:latest localhost:5500/uas_kpt_dfs-x-datanode1:v2
   docker tag uas_kpt_dfs-x-datanode2:latest localhost:5500/uas_kpt_dfs-x-datanode2:v2
   docker tag uas_kpt_dfs-x-datanode3:latest localhost:5500/uas_kpt_dfs-x-datanode3:v2
   docker push localhost:5500/uas_kpt_dfs-x-master:v2
   docker push localhost:5500/uas_kpt_dfs-x-datanode1:v2
   docker push localhost:5500/uas_kpt_dfs-x-datanode2:v2
   docker push localhost:5500/uas_kpt_dfs-x-datanode3:v2
   ```
   Catatan: `kubectl apply -f k8s/` pertama kali bisa gagal membuat
   Deployment dengan `namespaces "dfsx" not found` karena namespace baru
   dibuat — jalankan `kubectl apply` sekali lagi, langsung berhasil.
4. Matikan dulu stack Compose supaya port 5000–5003 di host bebas:
   ```bash
   docker compose down
   ```
   (Volume Compose tetap tersimpan, bisa dinyalakan lagi nanti.)

## Deploy

Dari folder proyek `UAS_KPT_DFS-X`:

```bash
kubectl apply -f k8s/
kubectl get pods -n dfsx -w
```

Tunggu sampai 4 Pod `Running` (master + 3 data node).

## Akses dari host (client di laptop)

Service memakai ClusterIP, jadi client di host dijangkau lewat
`kubectl port-forward` (4 proses, satu per Service):

```bash
kubectl port-forward -n dfsx svc/dfsx-master 5000:5000
kubectl port-forward -n dfsx svc/datanode1 5001:5001
kubectl port-forward -n dfsx svc/datanode2 5002:5002
kubectl port-forward -n dfsx svc/datanode3 5003:5003
```

Hosts file Windows sudah berisi `127.0.0.1 datanode1/2/3` (dari perbaikan
Docker Compose), jadi URL chunk `http://datanode1:5001/...` dari master
bisa dijangkau client di host. Setelah port-forward jalan:

```bash
python client\dfsx.py status
python experiments\run_experiments.py --master http://127.0.0.1:5000 --out-dir experiments\results-k8s
```

## Fault tolerance di Kubernetes (sudah dites 30 Nov 2026)

```bash
kubectl delete pod -n dfsx -l app=dfsx-datanode2   # Pod dibuat ulang otomatis oleh Deployment
python client\dfsx.py status
python client\dfsx.py repair
```

Hasil tes (file 1 MB, SHA-256 `5acaf647…`, tersimpan di node1+node2):
Pod baru dibuat Deployment dan Ready dalam ~35 detik; download saat itu
tetap berhasil dengan hash identik; `repair` menemukan replika sudah OK
(0 dipulihkan) karena Pod lama masih dalam masa grace period termination
saat dicek — jadi di Kubernetes ada dua lapis pemulihan: penggantian Pod
otomatis oleh Deployment, plus re-replikasi aplikasi (`/repair`, yang
sudah terbukti 1/1 chunk di mode Docker). Pod baru mulai dengan data
kosong (emptyDir); status akhir 0 file, 3 node HIDUP.

## Hasil eksperimen mode Kubernetes (30 Nov 2026)

100 file × 512 KB = 50 MB, replikasi 2x, chunk 1 MB, 100/100 hash OK:
upload **5,01 MB/detik** (latensi 0,1039 dtk, total 10,386 dtk),
download **14,14 MB/detik** (latensi 0,0405 dtk, total 4,051 dtk).
Hasil di `experiments/results-k8s/` (+ grafik di `grafik/`).
Lebih lambat dari Docker Compose (upload 8,54 / download 25,30) karena
tambahan hop port-forward + kube-proxy + control plane satu node.

Catatan: volume data node memakai `emptyDir`, jadi Pod baru mulai dengan
data kosong dan `repair` mengembalikan replikasi dari node yang masih hidup.
Untuk produksi, ganti `emptyDir` dengan PVC.

## Monitoring: Prometheus + Grafana (selesai 30 Nov 2026, ~01:00 WIB)

Modul monitoring (bagian dari bonus +5% rubrik, opsional di soal) sudah
jalan di namespace `monitoring`, manifest di `k8s/monitoring/`:

- **Metrik aplikasi** — master dan tiap data node mengekspos `GET /metrics`
  (library `prometheus-client`, ditambah ke `requirements.txt`):
  master: `dfsx_node_up{node}`, `dfsx_node_chunks{node}`,
  `dfsx_files_stored`, `dfsx_chunks_stored`, `dfsx_uploads_total`,
  `dfsx_downloads_total`, `dfsx_repairs_total`, `dfsx_chunks_repaired_total`;
  data node: `dfsx_datanode_chunks`, `dfsx_datanode_up`,
  `dfsx_chunk_puts_total`, `dfsx_chunk_gets_total`,
  `dfsx_chunk_deletes_total`. Master menghitung gauge node tiap scrape
  lewat heartbeat `/health` (timeout 2 dtk).
- **Prometheus** (`prom/prometheus:latest`) scrape `/metrics` keempat
  aplikasi tiap 15 dtk (config di `prometheus-config.yaml`), UI di
  `http://localhost:9090` (port-forward). Data TSDB di `emptyDir`
  (hilang kalau Pod dihapus; cukup untuk demo, produksi pakai PVC).
- **Grafana** (`grafana/grafana:latest`, v13.3.2), UI di
  `http://localhost:3000`, login demo `admin` / `admin123` (ganti untuk
  produksi). Datasource Prometheus dan dashboard **"DFS-X Monitoring"**
  (uid `dfsx-monitoring`) di-provision otomatis dari ConfigMap:
  panel node HIDUP, file tersimpan, total replika chunk, total
  upload/download, grafik chunk per node, grafik PUT/GET per detik,
  grafik status node (1 = hidup, 0 = mati).

Akses dari host — port-forward sudah ditambah ke Scheduled Task
`DFSX_K8sForward` (script `C:\Users\ahmad\start-k8s-forward.ps1`, 6 proses:
5000–5003 DFS-X + 9090 Prometheus + 3000 Grafana). Jalankan ulang task
itu kalau forward mati, lalu buka:
- Prometheus: http://localhost:9090 (cek Targets, semua 4 harus `up`)
- Grafana: http://localhost:3000 → Dashboards → DFS-X Monitoring

**Uji end-to-end yang sudah dilakukan (30 Nov 2026):** upload file
100 KB (1 chunk, replikasi 2x, node1+node2) → setelah satu interval
scrape, Prometheus menunjukkan `dfsx_files_stored = 1`,
`dfsx_node_chunks{node1} = 1`, `{node2} = 1`, `{node3} = 0`,
`dfsx_uploads_total = 1`; file lalu dihapus, status akhir 0 file.

**Pelajaran saat membangun monitoring:**
- `REGISTRY.register()` di prometheus_client langsung memanggil
  `collect()` saat registrasi — jadi collector harus didaftarkan
  SETELAH semua konstanta yang dipakai `collect()` terdefinisi
  (`NODE_NAMES`/`DATANODE_URLS` di master, `DATA_DIR` di data node).
  Awalnya registrasi di atas file → semua Pod v2 CrashLoopBackOff
  (`NameError`); diperbaiki dengan memindahkan registrasi ke akhir file.
- Jangan menduplikasi kunci YAML: `imagePullPolicy: Always` yang
  ditambahkan di bawah `image:` tidak berlaku karena baris
  `imagePullPolicy: IfNotPresent` lama masih ada di bawahnya (kunci
  terakhir yang menang) — `kubectl apply` bahkan melaporkan "unchanged".
  Hapus baris lama, baru `apply` benar-benar mengubah Deployment.
- `kubectl apply -f k8s/monitoring/` pertama gagal membuat ConfigMap
  Grafana karena namespace `monitoring` baru dibuat (race yang sama
  seperti `dfsx` dulu) — apply kedua berhasil.
