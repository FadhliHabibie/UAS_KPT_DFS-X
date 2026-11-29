"""DFS-X master: metadata, partisi hash, replikasi, heartbeat.

Jalan dengan env:
  PORT            - port HTTP master (default: 5000)
  MASTER_DATA_DIR - folder metadata.json (default: ./data)
  DATANODE_URLS   - daftar URL data node, dipisah koma, URUTAN PENTING
                    (default: http://localhost:5001,http://localhost:5002,http://localhost:5003)
                    Urutan URL = node1, node2, node3.

Alur (sesuai rencana):
  1. Client minta rencana penempatan: POST /plan
     -> master hitung partisi hash (SHA-256 nama file + indeks chunk,
        modulo jumlah node) + daftar node replika.
  2. Client PUT tiap chunk LANGSUNG ke data node yang ditunjuk.
  3. Client konfirmasi: POST /commit -> master verifikasi tiap chunk
     ada di >= 1 node, lalu simpan metadata (persisten di metadata.json).
  4. Download: client GET /files/<nama> (peta chunk), lalu GET chunk
     langsung dari data node pertama yang hidup.

Endpoint:
  GET    /status                  -> heartbeat tiap data node + jumlah file
  POST   /plan                    -> rencana penempatan chunk
  POST   /commit                  -> simpan metadata setelah chunk ter-upload
  GET    /files                   -> daftar file
  GET    /files/<nama>            -> metadata + peta chunk satu file
  GET    /files/<nama>/download   -> master merakit ulang file (jalan pintas demo)
  DELETE /files/<nama>            -> hapus metadata + semua chunk di node
  POST   /repair                  -> re-replikasi: salin chunk yang
                                     replikanya berkurang karena ada node mati
                                     ke node lain yang masih hidup, sampai
                                     jumlah replika kembali ke target.
                                     Dijalankan juga otomatis oleh watcher
                                     latar belakang tiap DFSX_REPAIR_INTERVAL_S
                                     detik (default 30 dtk; matikan dengan
                                     DFSX_AUTO_REPAIR=0, mis. saat eksperimen
                                     supaya angka throughput tidak terganggu).

Re-replikasi (tahap 25-27 Nov, selesai lebih awal 21 Nov 2026):
saat satu node mati permanen, tiap chunk yang tadinya ada di node itu
tinggal 1 replika. /repair mengambil chunk dari replika yang masih hidup
dan menyalinnya ke node hidup lain (urutan siklik setelah node primer),
lalu memperbarui metadata. File tetap bisa di-download selama >= 1
replika tiap chunk masih hidup; chunk yang semua replikanya hilang
tidak bisa dipulihkan dan dilaporkan di "unrepairable".
"""

import hashlib
import json
import os
import threading
import time

import requests
from flask import Flask, Response, abort, jsonify, request
from prometheus_client import REGISTRY, Counter, generate_latest, CONTENT_TYPE_LATEST
from prometheus_client.core import GaugeMetricFamily

app = Flask(__name__)

# --- Metrik Prometheus (monitoring, 30 Nov 2026) -------------------------
# Counter naik saat operasi berhasil; gauge dihitung ulang tiap scrape
# oleh DFSXCollector (cek heartbeat node + baca metadata).
UPLOADS_TOTAL = Counter("dfsx_uploads_total", "File yang berhasil di-commit (upload)")
DOWNLOADS_TOTAL = Counter("dfsx_downloads_total", "File yang di-download lewat master")
REPAIRS_TOTAL = Counter("dfsx_repairs_total", "Putaran repair yang dijalankan")
CHUNKS_REPAIRED_TOTAL = Counter("dfsx_chunks_repaired_total", "Chunk yang dipulihkan repair")


class DFSXCollector:
    """Gauge DFS-X, dihitung saat Prometheus scrape /metrics."""

    def collect(self):
        up = GaugeMetricFamily(
            "dfsx_node_up", "Data node hidup (1) atau mati (0)", labels=["node"]
        )
        chunks = GaugeMetricFamily(
            "dfsx_node_chunks", "Jumlah chunk yang disimpan data node", labels=["node"]
        )
        for name, url in zip(NODE_NAMES, DATANODE_URLS):
            alive, n = node_alive(url)
            up.add_metric([name], 1 if alive else 0)
            chunks.add_metric([name], n)
        yield up
        yield chunks
        meta = load_meta()
        files = GaugeMetricFamily("dfsx_files_stored", "Jumlah file yang tersimpan")
        files.add_metric([], len(meta))
        yield files
        total_chunks = GaugeMetricFamily(
            "dfsx_chunks_stored", "Jumlah replika chunk di metadata (semua file)"
        )
        total_chunks.add_metric(
            [], sum(len(info.get("chunks", [])) for info in meta.values())
        )
        yield total_chunks


# Pendaftaran collector dilakukan di akhir file (sebelum __main__):
# prometheus_client memanggil collect() saat register, jadi NODE_NAMES
# dan DATANODE_URLS harus sudah terdefinisi.

PORT = int(os.environ.get("PORT", "5000"))
DATA_DIR = os.environ.get(
    "MASTER_DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
)
os.makedirs(DATA_DIR, exist_ok=True)
META_FILE = os.path.join(DATA_DIR, "metadata.json")

DATANODE_URLS = [
    u.rstrip("/")
    for u in os.environ.get(
        "DATANODE_URLS",
        "http://localhost:5001,http://localhost:5002,http://localhost:5003",
    ).split(",")
    if u.strip()
]
NODE_NAMES = [f"node{i + 1}" for i in range(len(DATANODE_URLS))]


def load_meta():
    if os.path.isfile(META_FILE):
        with open(META_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_meta(meta):
    tmp = META_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    os.replace(tmp, META_FILE)


def chunk_id_for(filename: str, index: int) -> str:
    # ID chunk stabil + aman URL: hash nama file + indeks, bukan nama mentah.
    prefix = hashlib.sha256(filename.encode()).hexdigest()[:12]
    return f"{prefix}-{index:04d}"


def place_chunk(filename: str, index: int, replication: int) -> list[int]:
    """Partisi hash: node primer = SHA-256(nama:index) mod jumlah node,
    replika = node berikutnya secara siklik."""
    digest = int(hashlib.sha256(f"{filename}:{index}".encode()).hexdigest(), 16)
    primary = digest % len(DATANODE_URLS)
    n = max(1, min(replication, len(DATANODE_URLS)))
    return [(primary + i) % len(DATANODE_URLS) for i in range(n)]


def node_alive(url: str, timeout: float = 2.0):
    try:
        r = requests.get(url + "/health", timeout=timeout)
        if r.status_code == 200:
            return True, r.json().get("chunks", 0)
    except requests.RequestException:
        pass
    return False, 0


def chunk_present(url: str, chunk_id: str) -> bool:
    """True bila chunk ada di node itu (HEAD 200); False bila node mati / tidak ada."""
    try:
        r = requests.head(url + "/chunk/" + chunk_id, timeout=2)
        return r.status_code == 200
    except requests.RequestException:
        return False


def repair_once() -> dict:
    """Satu putaran re-replikasi untuk semua file di metadata.

    Untuk tiap chunk yang jumlah replika hidupnya < target: ambil isi chunk
    dari satu replika yang masih hidup, salin ke node hidup lain (urutan
    siklik setelah node primer), perbarui metadata. Mengembalikan ringkasan.
    """
    meta = load_meta()
    summary = {
        "files_checked": len(meta),
        "chunks_checked": 0,
        "already_ok": 0,
        "repaired_chunks": 0,
        "unrepairable": [],
    }
    changed = False
    for filename, info in meta.items():
        desired = int(info.get("replication", 2))
        for ch in info.get("chunks", []):
            summary["chunks_checked"] += 1
            chunk_id = ch["id"]
            # Replika yang masih benar-benar ada (node hidup + HEAD 200).
            # Pasangan (nama, URL) yang mati DIBUANG dari metadata, supaya
            # jumlah replika tercatat tetap sama dengan target, bukan
            # membengkak (mis. 3 URL padahal 1 node-nya sudah mati).
            live_pairs = [
                (name, url)
                for name, url in zip(ch.get("nodes", []), ch.get("urls", []))
                if chunk_present(url, chunk_id)
            ]
            if len(live_pairs) != len(ch.get("urls", [])):
                ch["nodes"] = [n for n, _ in live_pairs]
                ch["urls"] = [u for _, u in live_pairs]
                changed = True
            holders = list(range(len(live_pairs)))
            if len(holders) >= desired:
                summary["already_ok"] += 1
                continue
            if not holders:
                summary["unrepairable"].append(
                    {"file": filename, "chunk": chunk_id, "have": 0, "want": desired}
                )
                continue
            # Ambil isi chunk dari satu replika yang masih hidup.
            try:
                r = requests.get(
                    ch["urls"][holders[0]] + "/chunk/" + chunk_id, timeout=30
                )
                if r.status_code != 200:
                    raise requests.RequestException(f"GET chunk {r.status_code}")
                data = r.content
            except requests.RequestException:
                summary["unrepairable"].append(
                    {"file": filename, "chunk": chunk_id,
                     "have": len(holders), "want": desired}
                )
                continue
            # Calon node pengganti: node hidup yang belum menyimpan chunk ini,
            # diurutkan siklik setelah node primer (konsisten dgn place_chunk).
            primary = place_chunk(filename, int(ch.get("index", 0)), desired)[0]
            # Indeks node yang sudah menyimpan chunk ini (dari URL).
            have_idx = set()
            for j, url in enumerate(ch.get("urls", [])):
                if url in DATANODE_URLS:
                    have_idx.add(DATANODE_URLS.index(url))
            order = [(primary + k) % len(DATANODE_URLS)
                     for k in range(len(DATANODE_URLS))]
            for cand in order:
                if len(holders) >= desired:
                    break
                if cand in have_idx:
                    continue
                alive, _ = node_alive(DATANODE_URLS[cand])
                if not alive:
                    continue
                try:
                    put = requests.put(
                        DATANODE_URLS[cand] + "/chunk/" + chunk_id,
                        data=data, timeout=30,
                    )
                    if put.status_code not in (200, 201):
                        continue
                except requests.RequestException:
                    continue
                if not chunk_present(DATANODE_URLS[cand], chunk_id):
                    continue
                ch.setdefault("nodes", []).append(NODE_NAMES[cand])
                ch.setdefault("urls", []).append(DATANODE_URLS[cand])
                holders.append(cand)
                have_idx.add(cand)
                changed = True
            if len(holders) >= desired:
                summary["repaired_chunks"] += 1
            else:
                summary["unrepairable"].append(
                    {"file": filename, "chunk": chunk_id,
                     "have": len(holders), "want": desired}
                )
    if changed:
        save_meta(meta)
    return summary


def _auto_repair_loop(interval_s: float):
    """Watcher latar belakang: jalankan repair_once() tiap interval detik."""
    while True:
        time.sleep(interval_s)
        try:
            repair_once()
        except Exception:
            # Watcher tidak boleh mematikan master bila satu putaran gagal.
            pass


@app.route("/metrics", methods=["GET"])
def metrics():
    """Endpoint scrape Prometheus (lihat DFSXCollector di atas)."""
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


@app.route("/repair", methods=["POST"])
def repair():
    summary = repair_once()
    REPAIRS_TOTAL.inc()
    CHUNKS_REPAIRED_TOTAL.inc(summary.get("repaired_chunks", 0))
    return jsonify(summary)


@app.route("/status", methods=["GET"])
def status():
    nodes = []
    for name, url in zip(NODE_NAMES, DATANODE_URLS):
        alive, n_chunks = node_alive(url)
        nodes.append(
            {"name": name, "url": url, "alive": alive, "chunks": n_chunks}
        )
    meta = load_meta()
    return jsonify({"master": "ok", "nodes": nodes, "files": len(meta)})


@app.route("/plan", methods=["POST"])
def plan():
    body = request.get_json(force=True)
    filename = body.get("filename")
    size = int(body.get("size", 0))
    chunk_size = int(body.get("chunk_size", 1024 * 1024))
    replication = int(body.get("replication", 2))
    if not filename or size <= 0 or chunk_size <= 0:
        abort(400, "filename, size (>0), dan chunk_size (>0) wajib diisi")
    n_chunks = (size + chunk_size - 1) // chunk_size
    chunks = []
    for i in range(n_chunks):
        node_idx = place_chunk(filename, i, replication)
        chunks.append(
            {
                "index": i,
                "id": chunk_id_for(filename, i),
                "nodes": [NODE_NAMES[j] for j in node_idx],
                "urls": [DATANODE_URLS[j] for j in node_idx],
            }
        )
    return jsonify(
        {
            "filename": filename,
            "size": size,
            "chunk_size": chunk_size,
            "replication": replication,
            "chunks": chunks,
        }
    )


@app.route("/commit", methods=["POST"])
def commit():
    body = request.get_json(force=True)
    filename = body.get("filename")
    chunks = body.get("chunks", [])
    if not filename or not chunks:
        abort(400, "filename dan chunks wajib diisi")
    # Verifikasi: tiap chunk harus ada di >= 1 node yang ditunjuk.
    missing = []
    for ch in chunks:
        ok = False
        for url in ch.get("urls", []):
            try:
                r = requests.head(url + "/chunk/" + ch["id"], timeout=2)
                if r.status_code == 200:
                    ok = True
                    break
            except requests.RequestException:
                continue
        if not ok:
            missing.append(ch["id"])
    if missing:
        return jsonify({"error": "chunk belum ada di node manapun", "missing": missing}), 400
    meta = load_meta()
    meta[filename] = {
        "filename": filename,
        "size": body.get("size"),
        "chunk_size": body.get("chunk_size"),
        "replication": body.get("replication"),
        "chunks": chunks,
    }
    save_meta(meta)
    UPLOADS_TOTAL.inc()
    return jsonify({"stored": True, "filename": filename, "chunks": len(chunks)}), 201


@app.route("/files", methods=["GET"])
def list_files():
    meta = load_meta()
    return jsonify(
        [
            {"filename": name, "size": info.get("size"), "chunks": len(info.get("chunks", []))}
            for name, info in meta.items()
        ]
    )


@app.route("/files/<path:filename>", methods=["GET"])
def get_file(filename):
    meta = load_meta()
    if filename not in meta:
        abort(404)
    return jsonify(meta[filename])


@app.route("/files/<path:filename>/download", methods=["GET"])
def download_file(filename):
    """Jalan pintas demo: master merakit ulang file dari chunk.
    Client normal (client/dfsx.py) mengambil chunk langsung dari node."""
    meta = load_meta()
    if filename not in meta:
        abort(404)
    info = meta[filename]
    DOWNLOADS_TOTAL.inc()

    def generate():
        for ch in info["chunks"]:
            data = None
            for url in ch["urls"]:
                try:
                    r = requests.get(url + "/chunk/" + ch["id"], timeout=5)
                    if r.status_code == 200:
                        data = r.content
                        break
                except requests.RequestException:
                    continue
            if data is None:
                raise RuntimeError(f"chunk {ch['id']} tidak bisa diambil dari node manapun")
            yield data

    return Response(
        generate(),
        mimetype="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.route("/files/<path:filename>", methods=["DELETE"])
def delete_file(filename):
    meta = load_meta()
    if filename not in meta:
        abort(404)
    info = meta.pop(filename)
    save_meta(meta)
    deleted, failed = 0, 0
    for ch in info["chunks"]:
        for url in ch["urls"]:
            try:
                r = requests.delete(url + "/chunk/" + ch["id"], timeout=2)
                if r.status_code == 200:
                    deleted += 1
                else:
                    failed += 1
            except requests.RequestException:
                failed += 1
    return jsonify({"deleted": True, "filename": filename, "chunk_deletes_ok": deleted})


try:
    REGISTRY.register(DFSXCollector())
except ValueError:
    pass  # sudah terdaftar (mis. modul di-reload)

if __name__ == "__main__":
    if os.environ.get("DFSX_AUTO_REPAIR", "1") != "0":
        interval = float(os.environ.get("DFSX_REPAIR_INTERVAL_S", "30"))
        t = threading.Thread(
            target=_auto_repair_loop, args=(interval,), daemon=True
        )
        t.start()
    app.run(host="0.0.0.0", port=PORT)
