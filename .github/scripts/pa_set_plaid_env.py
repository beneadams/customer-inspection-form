"""Put the Plaid Sandbox keys into MMM Sales' private env file on PythonAnywhere, then reload the site.

Runs inside the GitHub Actions "Plaid Sandbox" workflow only. Reads PA_API_TOKEN, PLAID_CLIENT_ID and
PLAID_SECRET from the environment and prints no values: only what changed by key name.
"""
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

PA_USER = "mmmsales"
PA_API = "https://www.pythonanywhere.com/api/v0/user/%s/" % PA_USER
ENV_PATH = "/home/mmmsales/mmm/private/env"
DOMAIN = "mmmsales.pythonanywhere.com"
KEYS = ("PLAID_ENV", "PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_DB")


def req(method, path, data=None, headers=None):
    h = {"Authorization": "Token " + os.environ["PA_API_TOKEN"]}
    h.update(headers or {})
    r = urllib.request.Request(PA_API + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def merged(old_text, client_id, secret):
    """Drop any existing PLAID_* lines and append the Sandbox ones. Other lines stay as they are."""
    keep = [ln for ln in old_text.splitlines() if ln.split("=", 1)[0].strip() not in KEYS]
    for v in (client_id, secret):
        if not v or "\n" in v or "\r" in v or v != v.strip():
            raise ValueError("a Plaid value is empty or has spaces/new lines")
    keep += ["PLAID_ENV=sandbox", "PLAID_CLIENT_ID=" + client_id, "PLAID_SECRET=" + secret,
             "PLAID_DB=/home/mmmsales/mmm/data/plaid.sqlite3"]
    return "\n".join(keep) + "\n"


def main():
    for k in ("PA_API_TOKEN", "PLAID_CLIENT_ID", "PLAID_SECRET"):
        if not os.environ.get(k):
            print("Missing %s in this workflow's secrets" % k)
            return 2
    st, body = req("GET", "files/path" + ENV_PATH)
    if st != 200:
        print("Could not read the server env file (HTTP %d)" % st)
        return 1
    try:
        text = merged(body.decode(), os.environ["PLAID_CLIENT_ID"], os.environ["PLAID_SECRET"])
    except ValueError as e:
        print("Refusing to write: %s" % e)
        return 1
    b = uuid.uuid4().hex
    data = ("--%s\r\nContent-Disposition: form-data; name=\"content\"; filename=\"env\"\r\n"
            "Content-Type: text/plain\r\n\r\n" % b).encode() + text.encode() + ("\r\n--%s--\r\n" % b).encode()
    st, _ = req("POST", "files/path" + ENV_PATH, data, {"Content-Type": "multipart/form-data; boundary=" + b})
    if st not in (200, 201):
        print("Could not write the server env file (HTTP %d)" % st)
        return 1
    print("Server env updated: %s" % ", ".join(KEYS))
    st, body = req("POST", "webapps/%s/reload/" % DOMAIN)
    if st != 200:
        print("Env saved but reload failed (HTTP %d)" % st)
        return 1
    print("Site reloaded:", json.loads(body or b"{}").get("status", "OK"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
