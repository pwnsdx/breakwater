#!/bin/sh
# Build the isolated Linux client from a pinned, local release archive.
set -eu
if [ "$#" -ne 2 ] || [ "$(uname -s)" != Linux ]; then
    echo "Usage on Linux: $0 openvpn-2.7.10.tar.gz OUTPUT" >&2
    exit 2
fi
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
build=$(mktemp -d)
trap 'rm -rf -- "${build:?}"' EXIT
trap 'exit 1' HUP INT TERM
cp -- "$1" "$build/source.tar.gz"
(
    cd "$build"
    echo '0584613ade97a5ab67bf3e7b99feaaf6a70d50f8a2600a66cc32ed2458d64d63  source.tar.gz' | sha256sum --check
    tar -xzf source.tar.gz
    cd openvpn-2.7.10
    patch --batch --fuzz=0 -p1 < "$here/receipts.patch"
    ./configure --disable-dco --disable-lz4 --disable-lzo --disable-comp-stub \
        --disable-plugins --disable-plugin-auth-pam --disable-plugin-down-root \
        --disable-ntlm --disable-dns-updown-by-default --disable-unit-tests \
        CFLAGS="-O2 -fPIE -fstack-protector-strong -D_FORTIFY_SOURCE=2" \
        LDFLAGS="-pie -Wl,-z,relro,-z,now"
    make -j"${JOBS:-2}"
)
install -m 0755 -- "$build/openvpn-2.7.10/src/openvpn/openvpn" "$2"
