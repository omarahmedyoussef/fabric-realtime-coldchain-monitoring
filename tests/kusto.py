"""Minimal REST client for the Kusto emulator (Kustainer) used in CI. No auth, no SDK."""
import json
import time
import urllib.request


class Kusto:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _post(self, path: str, db: str, csl: str) -> dict:
        body = json.dumps({"db": db, "csl": csl}).encode()
        req = urllib.request.Request(self.url + path, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{e.code} for:\n{csl[:400]}\n---\n{e.read().decode()[:2000]}") from None

    def mgmt(self, db: str, csl: str) -> list[dict]:
        return self._rows(self._post("/v1/rest/mgmt", db, csl))

    def query(self, db: str, csl: str) -> list[dict]:
        return self._rows(self._post("/v1/rest/query", db, csl))

    @staticmethod
    def _rows(resp: dict) -> list[dict]:
        t = resp["Tables"][0]
        cols = [c["ColumnName"] for c in t["Columns"]]
        return [dict(zip(cols, r)) for r in t["Rows"]]

    def wait_ready(self, seconds: int = 180) -> None:
        deadline = time.time() + seconds
        while True:
            try:
                self.mgmt("NetDefaultDB", ".show databases")
                return
            except Exception:
                if time.time() > deadline:
                    raise
                time.sleep(3)
