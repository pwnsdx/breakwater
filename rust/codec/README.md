# Linux exit client

Breakwater uses this dedicated OpenVPN 2.7.10 executable for the TCP exit
with both OpenVPN and IKEv2/IPsec entries. Both gateways run stock software.
For the Rust launcher, trust files and test environment, see the
[relay guide](../README.md).

## Build

On Debian or Ubuntu, install `build-essential`, `pkg-config`, `libssl-dev`,
`libcap-ng-dev` and `patch`. Obtain the upstream
[OpenVPN 2.7.10 release archive](https://swupdate.openvpn.net/community/releases/openvpn-2.7.10.tar.gz)
and verify its [signature](https://swupdate.openvpn.net/community/releases/openvpn-2.7.10.tar.gz.asc)
with a trusted OpenVPN release key. From this directory, build as a regular
user. The script runs offline and checks the archive against the pinned
SHA-256 before extraction.

```sh
mkdir -p ../target
./build.sh /path/to/openvpn-2.7.10.tar.gz ../target/breakwater-openvpn
../target/breakwater-openvpn --version
sudo install -D -o root -g root -m 0755 ../target/breakwater-openvpn /usr/local/libexec/breakwater-openvpn
```

The build links the system OpenSSL and libcap-ng libraries. Use a disposable
Linux lab with current system packages. This version pin serves reproducible
research and needs review before deployment.

## What changes

OpenVPN normally consumes authenticated MTU load replies internally.
[The patch](receipts.patch) also delivers each complete reply to the Rust
relay over the local AF_UNIX datagram socket. It runs only in a TLS client
using TCP and that socket backend. The relay can then distinguish cover
replies from application data and account for the occupied stream bytes.
The client stops if the expected 24 bytes of data-channel overhead are
missing or the receipt cannot be delivered. The TCP length prefix adds
two more bytes outside that calculation.

OpenVPN 2.7 can negotiate an eight-byte packet ID for data epochs. The
dedicated userspace TCP client requests the standard four-byte packet ID
when using its private Unix device. The AEAD cipher and authentication
checks stay in place. If a peer requires another format the session cannot
be admitted. No change is made to either server.

## License

OpenVPN is copyright 2002–2026 OpenVPN Inc and its contributors.
The patch and modified OpenVPN program use the [GNU GPL version 2](COPYRIGHT.GPL)
with the upstream [linking exceptions](COPYING), extended to these changes.
Redistributors must comply with those terms, including corresponding source
obligations. The [build script](build.sh) and the separate Rust relay use
the [MIT license](../LICENSE).
