"""FTP server for model snapshots ("model-store"), based on pyftpdlib.

Two accounts, least privilege:
    publisher  read + write (container A publishes new snapshots)
    reader     read only    (container B fetches snapshots; cannot damage the store)

Configuration (environment, all explicit in the Kubernetes manifest):
    FTP_ROOT              directory on the persistent volume       (default /srv/ftp)
    FTP_PORT              control port; > 1024 so the server runs as non-root (default 2121)
    FTP_PASV_PORTS        passive data port range "first-last"     (default 30000-30009)
    FTP_PERMIT_FOREIGN    1 = accept data connections from another IP than the control
                          connection (only needed if something in between rewrites source
                          addresses); default 0
    FTP_PUBLISHER_USER / FTP_PUBLISHER_PASSWORD
    FTP_READER_USER / FTP_READER_PASSWORD

The server answers PASV with its own (pod) IP; clients connect to it directly, which works
because pod IPs are routable inside the cluster (see model/snapshot_io.py).
FTP sends passwords and data in clear text: acceptable only inside the lab cluster.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise SystemExit(f"missing environment variable {name}")
    return value


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    root = Path(env("FTP_ROOT", "/srv/ftp"))
    (root / "snapshots").mkdir(parents=True, exist_ok=True)
    first, last = (int(p) for p in env("FTP_PASV_PORTS", "30000-30009").split("-"))

    auth = DummyAuthorizer()
    # e=cwd l=list r=retrieve | a=append d=delete f=rename m=mkdir w=store
    auth.add_user(
        env("FTP_PUBLISHER_USER"), env("FTP_PUBLISHER_PASSWORD"), str(root), "elradfmw"
    )
    auth.add_user(env("FTP_READER_USER"), env("FTP_READER_PASSWORD"), str(root), "elr")

    handler = FTPHandler
    handler.authorizer = auth
    handler.passive_ports = range(first, last + 1)
    handler.permit_foreign_addresses = env("FTP_PERMIT_FOREIGN", "0") == "1"
    handler.banner = "model-store ready"

    port = int(env("FTP_PORT", "2121"))
    server = FTPServer(("0.0.0.0", port), handler)
    logging.getLogger("model-store").info(
        "model-store: root=%s port=%d passive=%d-%d permit_foreign=%s",
        root,
        port,
        first,
        last,
        handler.permit_foreign_addresses,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
