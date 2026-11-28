#!/usr/bin/env python3
"""Runs ON the TrueNAS box, as the 'certdeploy' user, fed to `python3 -` over ssh by
cert-sync.sh on proxmox. Managed by Ansible (roles/proxmox_cert_sync). Do not edit by hand.

Imports the wildcard cert + key that cert-sync staged in /tmp, makes it the web UI
certificate, restarts the UI, and prunes older wildcard-* imports. Idempotent: if the
same cert (same expiry + serial) is already imported and in use, it does nothing.

Uses the local middleware client (unix socket) rather than `midclt`, so the private key
never appears on a command line / in `ps`. certdeploy only needs the CERTIFICATE_WRITE and
SYSTEM_GENERAL_WRITE roles.
"""
import os
import subprocess
import sys
import time

from truenas_api_client import Client

FULLCHAIN = "/tmp/.wc_fullchain.pem"
PRIVKEY = "/tmp/.wc_privkey.pem"
PREFIX = "wildcard-"


def cert_name(pem):
    p = subprocess.run(["openssl", "x509", "-noout", "-enddate", "-serial"],
                       input=pem, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("openssl could not parse the staged cert: " + p.stderr.strip()[:200])
    fields = dict(line.split("=", 1) for line in p.stdout.strip().splitlines())
    end = time.strptime(" ".join(fields["notAfter"].split()), "%b %d %H:%M:%S %Y %Z")
    return "%s%s-%s" % (PREFIX, time.strftime("%Y%m%d", end), fields["serial"][-6:].lower())


def main():
    try:
        cert = open(FULLCHAIN).read()
        key = open(PRIVKEY).read()
    finally:
        # Remove the staged key material immediately, success or not.
        for f in (FULLCHAIN, PRIVKEY):
            try:
                os.remove(f)
            except FileNotFoundError:
                pass

    name = cert_name(cert)
    with Client() as c:
        found = c.call("certificate.query", [["name", "=", name]], {"select": ["id"]})
        if found:
            cid = found[0]["id"]
            print("cert %s already imported (id %s)" % (name, cid))
        else:
            res = c.call("certificate.create", {
                "name": name,
                "create_type": "CERTIFICATE_CREATE_IMPORTED",
                "certificate": cert,
                "privatekey": key,
            }, job=True)
            cid = res["id"]
            print("imported %s (id %s)" % (name, cid))

        cfg = c.call("system.general.config")
        current = (cfg.get("ui_certificate") or {}).get("id")
        if current != cid:
            c.call("system.general.update", {"ui_certificate": cid})
            c.call("system.general.ui_restart")
            print("web UI now uses %s; UI restarting" % name)
        else:
            print("web UI already uses %s" % name)

        # Prune older wildcard imports that are no longer in use.
        for old in c.call("certificate.query", [["name", "^", PREFIX], ["id", "!=", cid]],
                          {"select": ["id", "name"]}):
            try:
                c.call("certificate.delete", old["id"], job=True)
                print("removed old %s" % old["name"])
            except Exception as e:
                print("WARN: could not remove %s: %s" % (old["name"], str(e)[:120]), file=sys.stderr)


if __name__ == "__main__":
    main()
