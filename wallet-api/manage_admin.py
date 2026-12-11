"""Seller accounts, run on the server only. There is no public sign-up.

  python3 manage_admin.py invite [--hours 24] [--note "Ben"] --base https://your-site
      Prints a one-time setup link. Whoever opens it first picks their own email and
      password, then must set up an authenticator app (two-step sign-in).
  python3 manage_admin.py list
  python3 manage_admin.py reset-2fa EMAIL    Lost phone: they set up two-step sign-in again at next sign-in.
  python3 manage_admin.py disable EMAIL      Block the account and sign it out everywhere.
  python3 manage_admin.py enable EMAIL

Uses CATALOG_DB (default catalog.sqlite3), the same as the server.
"""
import argparse
import time

import catalog


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("invite")
    i.add_argument("--hours", type=float, default=24)
    i.add_argument("--note", default="")
    i.add_argument("--base", default="http://localhost:5005")
    sub.add_parser("list")
    for name in ("reset-2fa", "disable", "enable"):
        sub.add_parser(name).add_argument("email")
    a = ap.parse_args()
    c = catalog.connect()

    if a.cmd == "invite":
        tok = catalog.make_invite(c, a.note, a.hours)
        # The token rides in the #fragment, so it never reaches server logs or other sites.
        print("%s/sales/admin.html#setup=%s" % (a.base.rstrip("/"), tok))
        print("Works once, until %s." % time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + a.hours * 3600)))
        return
    if a.cmd == "list":
        for r in c.execute("SELECT email,name,active,totp_secret IS NOT NULL AS tfa,created,last_login FROM admins ORDER BY created"):
            print("%-32s %-20s %s 2FA:%s last sign-in:%s" % (
                r["email"], r["name"], "active" if r["active"] else "DISABLED", "on" if r["tfa"] else "off",
                time.strftime("%Y-%m-%d %H:%M", time.localtime(r["last_login"])) if r["last_login"] else "never"))
        return
    r = c.execute("SELECT id FROM admins WHERE email=?", (a.email.lower(),)).fetchone()
    if not r:
        raise SystemExit("No seller account with that email.")
    aid = r[0]
    if a.cmd == "reset-2fa":
        c.execute("UPDATE admins SET totp_secret=NULL, totp_pending=NULL, totp_last_step=NULL WHERE id=?", (aid,))
        c.execute("DELETE FROM recovery_codes WHERE admin_id=?", (aid,))
    elif a.cmd == "disable":
        c.execute("UPDATE admins SET active=0 WHERE id=?", (aid,))
    else:
        c.execute("UPDATE admins SET active=1 WHERE id=?", (aid,))
    c.execute("DELETE FROM sessions WHERE admin_id=?", (aid,))
    c.execute("INSERT INTO audit(admin_id,action,at) VALUES(?,?,?)", (aid, "cli_" + a.cmd, int(time.time())))
    print("Done.")


if __name__ == "__main__":
    main()
