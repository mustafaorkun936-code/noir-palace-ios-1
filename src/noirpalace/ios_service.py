"""The existing application backend runs inside the iOS app process.

The listener is restricted to the device's loopback interface. The original
wallet, account, and game logic is deliberately unmodified. No process or
external browser is spawned.
"""
from pathlib import Path
import hashlib
import http.server
import sqlite3
import sys
import threading
from urllib.parse import urlsplit

APP_ROOT=Path(__file__).resolve().parent
PORT=8765


def local_navigation(url, port=PORT):
    destination=urlsplit(str(url))
    try:
        return (destination.scheme=='http' and destination.hostname in ('127.0.0.1','localhost') and destination.port==port and destination.username is None and destination.password is None) or str(url)=='about:blank'
    except (ValueError,TypeError):
        return False


class LocalService:
    def __init__(self,data_path,port=PORT):
        self.data_path=Path(data_path)
        self.port=port
        self.service=None
        self.worker=None

    def start(self):
        if self.service is not None:
            return f'http://127.0.0.1:{self.port}/'
        self.data_path.mkdir(parents=True,exist_ok=True)
        # Fail explicitly if the target's embedded standard library is missing
        # the primitives required by the existing account backend.
        hashlib.scrypt(b'np-runtime-check',salt=b'check',n=1024,r=8,p=1)
        with sqlite3.connect(':memory:') as db:
            db.execute('SELECT 1')
        # The unchanged backend uses its original absolute local imports.
        if str(APP_ROOT) not in sys.path:
            sys.path.insert(0,str(APP_ROOT))
        import server as backend
        if Path(backend.__file__).resolve().parent != APP_ROOT:
            raise RuntimeError('Unexpected server module path')
        backend.DB=self.data_path/'noir_palace.sqlite3'
        backend.init_db()
        service=http.server.ThreadingHTTPServer(('127.0.0.1',self.port),backend.Handler)
        self.port=service.server_port
        worker=threading.Thread(target=service.serve_forever,name='noir-local-service',daemon=True)
        try:
            worker.start()
        except BaseException:
            service.server_close()
            raise
        self.service,self.worker=service,worker
        return f'http://127.0.0.1:{self.port}/'

    def stop(self):
        service,worker=self.service,self.worker
        if service is None:
            return
        self.service,self.worker=None,None
        service.shutdown()
        service.server_close()
        if worker is not None:
            worker.join(timeout=3)
