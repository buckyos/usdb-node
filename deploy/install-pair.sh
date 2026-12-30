#!/bin/sh
# Run from the repository root. Installation alone never starts the listener.
set -eu
test "$(id -u)" = 0 || { echo "Run as root" >&2; exit 1; }
test -f remote/reader.py && test -f contracts/snapshot.schema.json
getent group usdbnode >/dev/null
/usr/bin/python3 -c 'import cryptography,jsonschema; from cryptography import x509; assert hasattr(x509.Certificate,"not_valid_after_utc")'
if ! getent passwd usdbnode-pair >/dev/null; then
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin usdbnode-pair
fi
test "$(id -Gn usdbnode-pair)" = usdbnode-pair
install -d -m 0755 /opt/usdbnode-pair /opt/usdbnode-pair/remote /opt/usdbnode-pair/contracts
install -m 0644 remote/reader.py remote/wire.py /opt/usdbnode-pair/remote/
install -m 0644 contracts/snapshot.schema.json /opt/usdbnode-pair/contracts/
install -m 0644 deploy/usdbnode-pair.service /etc/systemd/system/
install -m 0755 deploy/usdbnode-pair /usr/local/bin/
systemctl daemon-reload
echo "Installed. Configure /etc/usdbnode-pair.conf and start usdbnode-pair explicitly."
