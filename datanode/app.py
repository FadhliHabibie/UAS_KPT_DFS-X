"""DFS-X data node: menyimpan chunk file dan melayani REST chunk API.

Jalan dengan env:
  NODE_ID  - nama node ini, mis. node1 (default: node1)
  PORT     - port HTTP node ini (default: 5001)
  DATA_DIR - folder penyimpanan chunk (default: ./data)

Endpoint:
  GET    /health            -> {"node", "status", "chunks"}
  PUT    /chunk/<id>        -> simpan chunk (body = byte mentah)
  GET    /chunk/<id>        -> ambil chunk
  HEAD   /chunk/<id>        -> cek chunk ada atau tidak
  DELETE /chunk/<id>        -> hapus chunk
"""

import os

from flask import Flask, Response, abort, jsonify, request, send_file
from prometheus_client import REGISTRY, Counter, generate_latest, CONTENT_TYPE_LATEST
from prometheus_client.core import GaugeMetricFamily

app = Flask(__name__)

# --- Metrik Prometheus (monitoring, 30 Nov 2026) -------------------------
CHUNK_PUTS_TOTAL = Counter("dfsx_chunk_puts_total", "Chunk yang disimpan node ini")
CHUNK_GETS_TOTAL = Counter("dfsx_chunk_gets_total", "Chunk yang dibaca dari node ini")
CHUNK_DELETES_TOTAL = Counter(
    "dfsx_chunk_deletes_total", "Chunk yang dihapus dari node ini"
)


class DatanodeCollector:
    """Gauge data node, dihitung saat Prometheus scrape /metrics."""

    def collect(self):
        n = sum(
            1
            for f in os.listdir(DATA_DIR)
            if os.path.isfile(os.path.join(DATA_DIR, f))
        )
        chunks = GaugeMetricFamily(
            "dfsx_datanode_chunks", "Jumlah chunk yang disimpan node ini"
        )
        chunks.add_metric([], n)
        yield chunks
        up = GaugeMetricFamily("dfsx_datanode_up", "Node ini hidup (selalu 1)")
        up.add_metric([], 1)
        yield up


# Pendaftaran collector dilakukan di akhir file (sebelum __main__):
# prometheus_client memanggil collect() saat register, jadi DATA_DIR
# harus sudah terdefinisi.

NODE_ID = os.environ.get("NODE_ID", "node1")
PORT = int(os.environ.get("PORT", "5001"))
DATA_DIR = os.environ.get(
    "DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
)
os.makedirs(DATA_DIR, exist_ok=True)


def chunk_path(chunk_id: str) -> str:
    # Hanya nama file polos, cegah path traversal (mis. "../").
    return os.path.join(DATA_DIR, os.path.basename(chunk_id))


@app.route("/metrics", methods=["GET"])
def metrics():
    """Endpoint scrape Prometheus (lihat DatanodeCollector di atas)."""
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


@app.route("/health", methods=["GET"])
def health():
    n = sum(
        1
        for f in os.listdir(DATA_DIR)
        if os.path.isfile(os.path.join(DATA_DIR, f))
    )
    return jsonify({"node": NODE_ID, "status": "ok", "chunks": n})


@app.route("/chunk/<chunk_id>", methods=["PUT", "POST"])
def put_chunk(chunk_id):
    with open(chunk_path(chunk_id), "wb") as f:
        f.write(request.get_data())
    CHUNK_PUTS_TOTAL.inc()
    return jsonify({"node": NODE_ID, "chunk": chunk_id, "stored": True}), 201


@app.route("/chunk/<chunk_id>", methods=["GET"])
def get_chunk(chunk_id):
    path = chunk_path(chunk_id)
    if not os.path.isfile(path):
        abort(404)
    CHUNK_GETS_TOTAL.inc()
    return send_file(path, mimetype="application/octet-stream")


@app.route("/chunk/<chunk_id>", methods=["HEAD"])
def head_chunk(chunk_id):
    if os.path.isfile(chunk_path(chunk_id)):
        return "", 200
    abort(404)


@app.route("/chunk/<chunk_id>", methods=["DELETE"])
def delete_chunk(chunk_id):
    path = chunk_path(chunk_id)
    if os.path.isfile(path):
        os.remove(path)
        CHUNK_DELETES_TOTAL.inc()
        return jsonify({"node": NODE_ID, "chunk": chunk_id, "deleted": True})
    abort(404)


try:
    REGISTRY.register(DatanodeCollector())
except ValueError:
    pass  # sudah terdaftar (mis. modul di-reload)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
